import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
RENDERER = REPO / "images" / "gateway" / "render-config.py"
EXAMPLE = REPO / "config" / "xray.vless.example.json"
UUID = "00000000-0000-4000-8000-000000000001"
RELAY_IP = "203.0.113.10"
REALITY_PUBLIC_KEY = "A" * 43
REALITY_QUERY = (
    f"security=reality&type=tcp&sni=relay.example.com&fp=firefox&pbk={REALITY_PUBLIC_KEY}"
    "&sid=0123456789abcdef&flow=xtls-rprx-vision"
)


class RenderConfigTests(unittest.TestCase):
    def render(self, contents, relay_ip=RELAY_IP, relay_port="443"):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            destination = Path(directory) / "output.json"
            source.write_bytes(contents)
            result = subprocess.run(
                [sys.executable, RENDERER, source, destination, relay_ip, relay_port],
                capture_output=True,
                check=False,
            )
            return result, destination.read_bytes() if destination.exists() else None

    def render_link(self, authority="relay.example.com:443", query="security=tls", **fields):
        link = f"vless://{UUID}@{authority}?{query}#Example"
        return self.render(json.dumps({"vless_url": link, **fields}).encode())

    def test_example_produces_a_fixed_tls_relay_with_blocked_default(self):
        result, output = self.render(EXAMPLE.read_bytes())
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        config = json.loads(output)
        self.assertEqual(config["outbounds"][0]["protocol"], "blackhole")
        outbound = config["outbounds"][1]
        self.assertEqual(outbound["settings"]["address"], RELAY_IP)
        self.assertEqual(outbound["settings"]["port"], 443)
        self.assertEqual(outbound["settings"]["id"], UUID)
        self.assertEqual(outbound["streamSettings"]["security"], "tls")
        self.assertEqual(outbound["streamSettings"]["tlsSettings"], {
            "serverName": "relay.example.com",
            "fingerprint": "unsafe",
        })
        self.assertEqual(config["routing"]["rules"][0]["outboundTag"], outbound["tag"])

    def test_websocket_path_and_host_are_decoded(self):
        result, output = self.render_link(
            query="security=tls&type=ws&path=%2Fproxy%3Fkey%3Da%252Fb&host=ws.example.com"
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        stream = json.loads(output)["outbounds"][1]["streamSettings"]
        self.assertEqual(stream["network"], "ws")
        self.assertEqual(stream["wsSettings"], {"path": "/proxy?key=a%2Fb", "host": "ws.example.com"})

    def test_websocket_without_host_uses_xray_tls_name_fallback(self):
        result, output = self.render_link(
            authority=f"{RELAY_IP}:443", query="security=tls&type=ws&sni=ws.example.com"
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        stream = json.loads(output)["outbounds"][1]["streamSettings"]
        self.assertEqual(stream["tlsSettings"]["serverName"], "ws.example.com")
        self.assertEqual(stream["wsSettings"], {"path": "/"})

    def test_reality_link_keeps_its_transport_settings_and_fixed_relay(self):
        result, output = self.render_link(query=REALITY_QUERY)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout + result.stderr, b"")
        config = json.loads(output)
        outbound = config["outbounds"][1]
        self.assertEqual(outbound["settings"], {
            "address": RELAY_IP, "port": 443, "id": UUID, "encryption": "none",
            "flow": "xtls-rprx-vision",
        })
        self.assertEqual(outbound["streamSettings"], {
            "network": "raw",
            "security": "reality",
            "realitySettings": {
                "serverName": "relay.example.com",
                "password": REALITY_PUBLIC_KEY,
                "shortId": "0123456789abcdef",
                "fingerprint": "firefox",
            },
        })
        self.assertEqual(config["outbounds"][0]["protocol"], "blackhole")
        self.assertEqual(config["routing"]["rules"][0]["outboundTag"], outbound["tag"])

    def test_mismatched_destination_and_unsupported_options_fail_without_echoing_secret(self):
        cases = [
            ("203.0.113.11:443", "security=tls"),
            ("relay.example.com:8443", "security=tls"),
            ("relay.example.com:443", "security=none"),
            ("relay.example.com:443", "security=reality"),
            ("relay.example.com:443", "security=tls&fp=chrome"),
            ("relay.example.com:443", "security=tls&allowInsecure=true"),
            ("relay.example.com:443", "security=tls&sni=fromMitm"),
            ("relay.example.com:443", "security=tls&security=tls"),
            ("relay.example.com:443", "security=tls&type=ws&path=%2Fbad%0D%0Aheader"),
            ("203.0.113.11:443", REALITY_QUERY),
            ("relay.example.com:443", REALITY_QUERY.replace("type=tcp", "type=ws")),
            ("relay.example.com:443", REALITY_QUERY.replace(REALITY_PUBLIC_KEY, "invalid-key")),
            ("relay.example.com:443", REALITY_QUERY.replace("sid=0123456789abcdef", "sid=abc")),
            ("relay.example.com:443", REALITY_QUERY.replace("&fp=firefox", "")),
            ("relay.example.com:443", REALITY_QUERY + "&allowInsecure=true"),
        ]
        for authority, query in cases:
            with self.subTest(authority=authority, query=query):
                result, output = self.render_link(authority=authority, query=query)
                self.assertEqual(result.returncode, 1)
                self.assertIsNone(output)
                self.assertNotIn(UUID.encode(), result.stdout + result.stderr)
                self.assertNotIn(b"vless://", result.stdout + result.stderr)
                self.assertNotIn(REALITY_PUBLIC_KEY.encode(), result.stdout + result.stderr)

    def test_extra_wrapper_fields_are_rejected(self):
        result, output = self.render_link(outbounds=[])
        self.assertEqual(result.returncode, 1)
        self.assertIsNone(output)

    def test_existing_native_json_and_jsonc_are_preserved(self):
        for source in (b'{"inbounds":[],"outbounds":[]}\n', b'{/* native Xray JSONC */ "inbounds":[]}'):
            with self.subTest(source=source):
                result, output = self.render(source)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(output, source)


if __name__ == "__main__":
    unittest.main()
