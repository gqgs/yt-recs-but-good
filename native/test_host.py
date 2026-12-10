"""Offline unit tests; never contact Google or use the real keyring."""
import io
import json
import pathlib
import struct
import tempfile
import unittest
import urllib.parse
from unittest.mock import Mock
import host

CLIENT = {"client_id": "123-example.apps.googleusercontent.com", "client_secret": "synthetic"}
ACCESS = {"access_token": "synthetic-access", "expires_in": 3600}
GRANT = {**ACCESS, "refresh_token": "synthetic-refresh"}
ORIGIN = "chrome-extension://" + "a"*32 + "/"

class OAuthTests(unittest.TestCase):
    def test_native_message(self):
        buffer = io.BytesIO()
        host.write_message(buffer, {"action": "get_token", "interactive": False})
        buffer.seek(0)
        self.assertEqual(host.read_message(buffer), {"action": "get_token", "interactive": False})
        with self.assertRaises(host.AuthError):
            host.read_message(io.BytesIO(struct.pack("=I", host.MAX_MESSAGE+1)))
    def test_pkce_scope_offline(self):
        url = urllib.parse.urlsplit(host.authorization_url(CLIENT, "http://127.0.0.1:1234/oauth2", "state", "verifier"))
        self.assertEqual(url.netloc, "accounts.google.com")
        q = urllib.parse.parse_qs(url.query)
        self.assertEqual(q["scope"], [host.SCOPE])
        self.assertEqual(q["response_type"], ["code"])
        self.assertEqual(q["access_type"], ["offline"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertNotIn("client_secret", q)
        self.assertNotIn("code_verifier", q)
    def test_silent_refresh_and_rotation(self):
        ring = Mock()
        ring.lookup.return_value = "existing-refresh"
        exchange = Mock(return_value=GRANT)
        grant = Mock()
        result = host.get_token(CLIENT, False, ring, exchange, grant)
        self.assertEqual(result, {"ok": True, "token": "synthetic-access", "expiresInSeconds": 3600})
        exchange.assert_called_once_with(CLIENT, {"grant_type": "refresh_token", "refresh_token": "existing-refresh"})
        ring.store.assert_called_once_with(CLIENT, "synthetic-refresh")
        grant.assert_not_called()
    def test_silent_no_prompt_or_fallback_after_revocation(self):
        ring = Mock()
        ring.lookup.return_value = "existing-refresh"
        exchange = Mock(side_effect=host.InvalidGrant("revoked"))
        grant = Mock()
        result = host.get_token(CLIENT, False, ring, exchange, grant)
        self.assertEqual(result["code"], "needs_auth")
        ring.forget.assert_called_once_with(CLIENT)
        grant.assert_not_called()
    def test_new_grant_requires_interactive_and_stores_only_refresh(self):
        ring = Mock()
        ring.lookup.return_value = None
        exchange = Mock()
        grant = Mock(return_value=GRANT)
        self.assertEqual(host.get_token(CLIENT, False, ring, exchange, grant)["code"], "needs_auth")
        grant.assert_not_called()
        self.assertTrue(host.get_token(CLIENT, True, ring, exchange, grant)["ok"])
        ring.store.assert_called_once_with(CLIENT, "synthetic-refresh")
        exchange.assert_not_called()
    def test_transient_exchange_failure_does_not_erase_grant(self):
        ring = Mock()
        ring.lookup.return_value = "existing-refresh"
        grant = Mock()
        with self.assertRaises(host.AuthError):
            host.get_token(CLIENT, True, ring, Mock(side_effect=host.AuthError("temporary")), grant)
        ring.forget.assert_not_called()
        grant.assert_not_called()
    def test_wrong_origin_and_unknown_action_are_rejected(self):
        config = {"installed": CLIENT, "extension_origin": ORIGIN}
        ring = Mock()
        with self.assertRaises(host.AuthError):
            host.process({"action":"forget"}, "chrome-extension://"+"b"*32+"/", config, ring)
        with self.assertRaises(host.AuthError):
            host.process({"action":"arbitrary", "url":"https://example.com"}, ORIGIN, config, ring)
        ring.forget.assert_not_called()
        self.assertTrue(host.process({"action":"forget"}, ORIGIN, config, ring)["ok"])
        ring.forget.assert_called_once_with(CLIENT)
    def test_private_config(self):
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "desktop.json"
            path.write_text(json.dumps({"installed":CLIENT, "extension_origin":ORIGIN}))
            path.chmod(0o644)
            with self.assertRaises(host.AuthError):
                host.load_config(path)
            path.chmod(0o600)
            self.assertEqual(host.load_config(path)["extension_origin"], ORIGIN)

if __name__ == "__main__":
    unittest.main()
