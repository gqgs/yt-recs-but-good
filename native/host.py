#!/usr/bin/env python3
"""Linux native messaging host for a private, read-only Google OAuth grant."""
import base64
import hashlib
import http.server
import json
import os
import pathlib
import re
import secrets
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
HOST = "org.gqgs.yt_recs_oauth"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
CONFIG = pathlib.Path(os.environ.get("XDG_CONFIG_HOME", pathlib.Path.home() / ".config")) / "yt-recs-but-good" / "desktop-oauth.json"
MAX_MESSAGE = 4096

class AuthError(Exception):
    pass

class InvalidGrant(AuthError):
    pass

def read_message(stream):
    header = stream.read(4)
    if len(header) != 4:
        raise AuthError("Invalid native message.")
    length = struct.unpack("=I", header)[0]
    if not 0 < length <= MAX_MESSAGE:
        raise AuthError("Invalid native message.")
    body = stream.read(length)
    if len(body) != length:
        raise AuthError("Incomplete native message.")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise AuthError("Invalid native message.")
    return value

def write_message(stream, value):
    data = json.dumps(value, separators=(",", ":")).encode()
    stream.write(struct.pack("=I", len(data)) + data)
    stream.flush()

def load_config(path=CONFIG):
    if not path.exists():
        raise AuthError("Desktop OAuth helper is not configured.")
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise AuthError("Desktop OAuth configuration must be private (mode 0600).")
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or not isinstance(config.get("installed"), dict):
        raise AuthError("Invalid desktop OAuth configuration.")
    client = config["installed"]
    if not re.fullmatch(r"[A-Za-z0-9-]+\.apps\.googleusercontent\.com", client.get("client_id", "")):
        raise AuthError("Configure a Google Desktop app OAuth client.")
    if not isinstance(client.get("client_secret"), str) or not client["client_secret"]:
        raise AuthError("Desktop OAuth client JSON is incomplete.")
    if not re.fullmatch(r"chrome-extension://[a-p]{32}/", config.get("extension_origin", "")):
        raise AuthError("Invalid extension origin in helper configuration.")
    return config

def keyring_args(client):
    return ["application", HOST, "client_id", client["client_id"]]

class Keyring:
    def lookup(self, client):
        result = subprocess.run(["secret-tool", "lookup", *keyring_args(client)], capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            return result.stdout.strip() or None
        if result.returncode == 1 and not result.stderr.strip():
            return None
        raise AuthError("Desktop keyring unavailable; unlock it and retry.")
    def store(self, client, token):
        result = subprocess.run(["secret-tool", "store", "--label=YouTube recommendations OAuth", *keyring_args(client)],
                                input=token, text=True, capture_output=True, timeout=20)
        if result.returncode:
            raise AuthError("Could not save the grant to the desktop keyring.")
    def forget(self, client):
        # A missing entry is harmless. Other failures are reported, never ignored.
        result = subprocess.run(["secret-tool", "clear", *keyring_args(client)], capture_output=True, text=True, timeout=15)
        if result.returncode not in (0, 1) or result.stderr.strip():
            raise AuthError("Could not clear the grant from the desktop keyring.")

def exchange(client, fields):
    data = urllib.parse.urlencode({"client_id": client["client_id"], "client_secret": client["client_secret"], **fields}).encode()
    request = urllib.request.Request(TOKEN, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read(4096)).get("error")
        except Exception:
            error = None
        if error == "invalid_grant":
            raise InvalidGrant("Google authorization was revoked or expired.") from None
        raise AuthError("Google authorization exchange failed; check the Desktop app client and consent configuration.") from None
    except (urllib.error.URLError, TimeoutError):
        raise AuthError("Google authorization service unavailable; retry later.") from None
    if not isinstance(result, dict):
        raise AuthError("Google returned an invalid token response.")
    token, seconds = result.get("access_token"), result.get("expires_in")
    if not isinstance(token, str) or not token or str(result.get("token_type", "")).lower() != "bearer" or not isinstance(seconds, int) or not 60 < seconds <= 86400:
        raise AuthError("Google returned an invalid access token.")
    scopes = result.get("scope")
    if scopes is not None and (not isinstance(scopes, str) or set(scopes.split()) != {SCOPE}):
        raise AuthError("Google returned an unexpected authorization scope.")
    return result

def authorization_url(client, redirect, state, verifier):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return AUTH + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })

def interactive_grant(client, exchanger=exchange):
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    outcome = {}
    class Callback(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()
        def log_message(self, *_):
            pass
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path)
            args = urllib.parse.parse_qs(path.query)
            valid = path.path == "/oauth2" and args.get("state") == [state]
            if not valid:
                self.send_error(400, "Invalid authorization response.")
                return
            if "error" in args:
                outcome["error"] = True
            elif len(args.get("code", [])) == 1 and args["code"][0]:
                outcome["code"] = args["code"][0]
            else:
                self.send_error(400, "Missing authorization code.")
                return
            body = b"Authorization response received. You can close this tab."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    with http.server.HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}/oauth2"
        subprocess.Popen(["xdg-open", authorization_url(client, redirect, state, verifier)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 115
        while not outcome and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in outcome:
        raise AuthError("Google authorization cancelled or timed out.")
    return exchanger(client, {"grant_type": "authorization_code", "code": outcome["code"],
                              "redirect_uri": redirect, "code_verifier": verifier})

def get_token(client, interactive, keyring, exchanger=exchange, grant=interactive_grant):
    refresh = keyring.lookup(client)
    if refresh:
        try:
            result = exchanger(client, {"grant_type": "refresh_token", "refresh_token": refresh})
        except InvalidGrant:
            keyring.forget(client)
            if not interactive:
                return {"ok": False, "code": "needs_auth", "error": "Google authorization expired or was revoked; authorize again."}
        else:
            if result.get("refresh_token"):
                keyring.store(client, result["refresh_token"])
            return {"ok": True, "token": result["access_token"], "expiresInSeconds": result["expires_in"]}
    if not interactive:
        return {"ok": False, "code": "needs_auth", "error": "Authorize the local YouTube OAuth helper from the extension popup."}
    result = grant(client)
    refresh = result.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise AuthError("Google did not grant offline access; check consent and reauthorize.")
    keyring.store(client, refresh)
    return {"ok": True, "token": result["access_token"], "expiresInSeconds": result["expires_in"]}

def process(request, origin, config, keyring):
    if origin != config["extension_origin"]:
        raise AuthError("Unauthorized native messaging caller.")
    client = config["installed"]
    action = request.get("action")
    if action == "forget" and set(request) == {"action"}:
        keyring.forget(client)
        return {"ok": True}
    if action == "get_token" and set(request) == {"action", "interactive"} and isinstance(request["interactive"], bool):
        return get_token(client, request["interactive"], keyring)
    raise AuthError("Unsupported request.")

def main():
    try:
        request = read_message(sys.stdin.buffer)
        config = load_config()
        result = process(request, sys.argv[1] if len(sys.argv) > 1 else "", config, Keyring())
    except AuthError as exc:
        result = {"ok": False, "code": "error", "error": str(exc)}
    except (OSError, ValueError, subprocess.SubprocessError, TypeError):
        # Never serialize raw exceptions, request contents, URLs or keyring output.
        result = {"ok": False, "code": "error", "error": "Local OAuth helper failed; check its configuration and desktop keyring."}
    write_message(sys.stdout.buffer, result)

if __name__ == "__main__":
    main()
