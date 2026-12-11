import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/bootstrap.py"
SPEC = importlib.util.spec_from_file_location("workspace_bootstrap", SCRIPT)
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)

LINK = "vless://00000000-0000-4000-8000-000000000001@1.1.1.1:8443?security=tls&type=tcp&sni=relay.example.com"
WORKER_IMAGE = "ghcr.io/example/claude-worker:1.0.0"
GATEWAY_IMAGE = "ghcr.io/example/xray-gateway:1.0.0"


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.workspace = self.root / "work projects"
        self.home.mkdir()
        self.workspace.mkdir()
        self.env_file = self.root / ".env"

    def test_first_setup_stores_only_the_link_in_a_private_file(self):
        terminal = Mock()
        terminal.isatty.return_value = True
        with (patch.object(Path, "home", return_value=self.home),
              patch.object(bootstrap.sys, "stdin", terminal),
              patch.object(bootstrap, "read_vless_link", return_value=LINK) as secret_prompt,
              patch("builtins.input", side_effect=[str(self.workspace), "", "", "", "pull", WORKER_IMAGE, GATEWAY_IMAGE]),
              patch("builtins.print") as output):
            bootstrap.configure(self.env_file)
        secret_prompt.assert_called_once()
        source, = self.home.glob(".claude-workspace/relay-*/vless.json")
        self.assertEqual(json.loads(source.read_bytes()), {"vless_url": LINK})
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(source.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(source.parent.stat().st_mode), 0o700)
        env = self.env_file.read_text(encoding="utf-8")
        self.assertIn(f"WORKSPACE_DIR='{self.workspace.as_posix()}'", env)
        self.assertIn(f"XRAY_CONFIG='{source.as_posix()}'", env)
        self.assertIn("XRAY_RELAY_IP='1.1.1.1'", env)
        self.assertIn("XRAY_RELAY_PORT='8443'", env)
        self.assertIn("XRAY_HEALTH_URL='https://example.com/'", env)
        self.assertIn(f"CLAUDE_WORKER_IMAGE='{WORKER_IMAGE}'", env)
        self.assertIn(f"XRAY_GATEWAY_IMAGE='{GATEWAY_IMAGE}'", env)
        self.assertNotIn(LINK, env)
        self.assertNotIn(LINK, str(output.mock_calls))

    def test_relay_must_be_public_and_match_the_link(self):
        for address in ("192.168.1.10", "224.0.0.1", "not-an-ip", "8.8.8.8"):
            with self.subTest(address=address), self.assertRaises((ValueError, bootstrap.RENDERER["ConfigError"])):
                bootstrap.relay_settings(LINK, lambda default: address)

    def test_settings_never_replace_an_existing_env_file(self):
        self.env_file.write_text("EXISTING=value\n", encoding="utf-8")
        private_root = self.home / ".claude-workspace"
        with self.assertRaises(FileExistsError):
            bootstrap.create_settings(self.env_file, private_root, self.workspace, {}, LINK.encode())
        self.assertEqual(self.env_file.read_text(encoding="utf-8"), "EXISTING=value\n")
        self.assertEqual(list(private_root.iterdir()), [])
        self.assertEqual(list(self.root.glob(".env.*.tmp")), [])

    def test_settings_reject_a_secret_directory_under_the_project_mount(self):
        with self.assertRaisesRegex(ValueError, "outside the mounted project"):
            bootstrap.create_settings(self.env_file, self.workspace / "secret", self.workspace, {}, LINK.encode())
        self.assertFalse(self.env_file.exists())
        self.assertFalse((self.workspace / "secret").exists())

    def test_repeated_start_uses_saved_settings_and_checks_auth_after_up(self):
        self.env_file.write_text("XRAY_CONFIG=fake.json\n", encoding="utf-8")
        ok = subprocess.CompletedProcess([], 0)
        cases = (
            ("build", {"claude-worker": {}, "xray-gateway": {}}, ["--build"]),
            ("pull", {"claude-worker": {"image": WORKER_IMAGE}, "xray-gateway": {"image": GATEWAY_IMAGE}},
             ["--no-build", "--pull", "missing"]),
        )
        for mode, services, flags in cases:
            model = subprocess.CompletedProcess([], 0, json.dumps({"services": services}).encode())
            with (self.subTest(mode=mode), patch.object(bootstrap, "ROOT", self.root),
                  patch.object(bootstrap.sys, "argv", ["bootstrap"]),
                  patch.object(bootstrap, "configure") as configure,
                  patch.dict(os.environ, {"XRAY_CONFIG": "stale.json", "CLAUDE_WORKER_IMAGE": "stale:image"}),
                  patch.object(bootstrap.subprocess, "run", side_effect=[model, ok, ok]) as run,
                  patch("builtins.print")):
                self.assertEqual(bootstrap.main(), 0)
                configure.assert_not_called()
                config, up, auth = run.call_args_list
                self.assertEqual(config.args[0][-3:], ["config", "--format", "json"])
                self.assertIn(str(self.env_file), up.args[0])
                override = ["-f", "compose.registry.yaml"] if mode == "pull" else []
                self.assertEqual(up.args[0][8:], [*override, "up", *flags, "--wait", "--wait-timeout", "60"])
                self.assertNotIn("XRAY_CONFIG", up.kwargs["env"])
                self.assertNotIn("CLAUDE_WORKER_IMAGE", up.kwargs["env"])
                self.assertEqual(auth.args[0][-4:], ["claude-worker", "claude", "auth", "status"])
                self.assertEqual("compose.registry.yaml" in auth.args[0], mode == "pull")
                self.assertEqual(auth.kwargs["stdout"], subprocess.DEVNULL)

    def test_incomplete_image_configuration_stops_before_startup(self):
        self.env_file.write_text(f"CLAUDE_WORKER_IMAGE='{WORKER_IMAGE}'\n", encoding="utf-8")
        services = {"claude-worker": {"image": WORKER_IMAGE}, "xray-gateway": {}}
        model = subprocess.CompletedProcess([], 0, json.dumps({"services": services}).encode())
        with (patch.object(bootstrap, "ROOT", self.root),
              patch.object(bootstrap.sys, "argv", ["bootstrap"]),
              patch.object(bootstrap.subprocess, "run", return_value=model) as run,
              patch("builtins.print")):
            with self.assertRaisesRegex(SystemExit, "Set both CLAUDE_WORKER_IMAGE and XRAY_GATEWAY_IMAGE"):
                bootstrap.main()
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
