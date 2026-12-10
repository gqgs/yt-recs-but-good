#!/usr/bin/env python3
"""Register the local Linux host for one explicit extension ID."""
import argparse
import json
import os
import pathlib
import re
import tempfile

HOST = "org.gqgs.yt_recs_oauth"
BASE = pathlib.Path(os.environ.get("XDG_CONFIG_HOME", pathlib.Path.home() / ".config"))
BROWSERS = {"brave": "BraveSoftware/Brave-Browser", "chrome": "google-chrome", "chromium": "chromium"}

def atomic_json(path, value, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        os.fchmod(out.fileno(), mode)
        json.dump(value, out, indent=2)
        out.write("\n")
        name = out.name
    os.replace(name, path)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", choices=BROWSERS, default="brave")
    parser.add_argument("--extension-id", required=True)
    parser.add_argument("--client-json", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch("[a-p]{32}", args.extension_id):
        parser.error("Copy the exact extension ID from the browser's extensions page.")
    client = json.loads(args.client_json.read_text()).get("installed")
    if not isinstance(client, dict) or not re.fullmatch(r"[A-Za-z0-9-]+\.apps\.googleusercontent\.com", client.get("client_id", "")) or not client.get("client_secret"):
        parser.error("Download the Desktop app OAuth client JSON (not the Web application client).")
    origin = f"chrome-extension://{args.extension_id}/"
    host = pathlib.Path(__file__).with_name("host.py").resolve()
    host.chmod(0o700)
    atomic_json(BASE / "yt-recs-but-good" / "desktop-oauth.json", {"installed": {"client_id": client["client_id"], "client_secret": client["client_secret"]}, "extension_origin": origin})
    atomic_json(BASE / BROWSERS[args.browser] / "NativeMessagingHosts" / (HOST + ".json"), {
        "name": HOST, "description": "Local read-only YouTube OAuth", "path": str(host),
        "type": "stdio", "allowed_origins": [origin],
    })
    print("Installed native OAuth helper. Reload the extension, then authorize once from its popup.")

if __name__ == "__main__":
    main()
