import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
import wfh_linux  # noqa: E402
import frp_ui  # noqa: E402


def config(**overrides):
    base = {"server_addr": "relay.test", "server_port": 7000, "token": 'tok"en\\x',
            "services": [wfh_linux.default_service("dev")]}
    base.update(overrides)
    return base


class ConfigTests(unittest.TestCase):
    def test_auto_name_uses_hostname_and_service(self):
        normalized = wfh_linux.validate(config(), host="buildbox")
        item = normalized["services"][0]
        self.assertEqual(item["proxy"], "buildbox-ssh")
        self.assertEqual((item["local_port"], item["remote_port_range"], item["ssh_user"]), (22, [6000, 6010], "dev"))
        self.assertEqual(normalized["hostname"], "buildbox")

    def test_invalid_settings_are_reported(self):
        for bad in (config(token=""), config(token="YOUR_TOKEN"), config(server_addr=""), config(server_port=0),
                    config(services=[]), config(services=[dict(wfh_linux.default_service("x"), ssh_user="Bad User")]),
                    config(services=[dict(wfh_linux.default_service("x"), remote_port_range=[7000, 6000])]),
                    config(services=[dict(wfh_linux.default_service("x"), service="FTP")])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                wfh_linux.validate(bad, host="buildbox")

    def test_disabled_services_are_skipped_and_duplicates_rejected(self):
        services = [wfh_linux.default_service("a"), dict(wfh_linux.default_service("b"), enabled=False)]
        self.assertEqual(len(wfh_linux.validate(config(services=services), host="h")["services"]), 1)
        with self.assertRaises(ValueError):
            wfh_linux.validate(config(services=[wfh_linux.default_service("a")] * 2), host="h")

    def test_frpc_config_is_valid_toml_with_annotations_wfh_reads(self):
        normalized = wfh_linux.validate(config(), host="buildbox")
        parsed = tomllib.loads(wfh_linux.frpc_config(normalized, {"buildbox-ssh": 6005}))
        self.assertEqual(parsed["auth"]["token"], 'tok"en\\x')
        self.assertFalse(parsed["loginFailExit"])
        proxy = parsed["proxies"][0]
        self.assertEqual((proxy["name"], proxy["localPort"], proxy["remotePort"]), ("buildbox-ssh", 22, 6005))
        self.assertEqual(proxy["annotations"], {"service": "SSH", "hostname": "buildbox", "platform": "linux",
                                                "ssh_user": "dev"})

    def test_service_without_port_is_left_out(self):
        normalized = wfh_linux.validate(config(), host="buildbox")
        self.assertNotIn("proxies", tomllib.loads(wfh_linux.frpc_config(normalized, {})))


class PortTests(unittest.TestCase):
    def services(self):
        return wfh_linux.validate(config(), host="m")["services"]

    def test_saved_port_first_then_next_after_refusal(self):
        allocator = wfh_linux.PortAllocator({"m-ssh": 6004})
        self.assertEqual(allocator.choose(self.services()), {"m-ssh": 6004})
        allocator.refuse("m-ssh", 6004)
        self.assertEqual(allocator.choose(self.services()), {"m-ssh": 6000})
        allocator.refuse("m-ssh", 6000)
        self.assertEqual(allocator.choose(self.services()), {"m-ssh": 6001})
        allocator.confirm("m-ssh", 6001)
        self.assertEqual(allocator.saved, {"m-ssh": 6001})

    def test_all_refused_starts_over(self):
        allocator = wfh_linux.PortAllocator()
        services = wfh_linux.validate(config(services=[dict(wfh_linux.default_service("x"), remote_port=6005)]),
                                      host="m")["services"]
        allocator.refuse("m-ssh", 6005)
        self.assertEqual(allocator.choose(services), {"m-ssh": 6005})


class LogTests(unittest.TestCase):
    LINES = {
        "2026-12-15 14:19:13.792 [I] [client/service.go:332] [a5ff] login to server success, get run id [a5ff]": ("login", None),
        "2026-12-15 14:08:51.345 [W] [client/service.go:323] [633c] connect to server error: token in login doesn't match token from configuration": ("token", None),
        "2026-12-15 14:19:13.792 [I] [client/control.go:174] [a5ff] [buildbox-ssh] start proxy success": ("started", "buildbox-ssh"),
        "2026-12-15 14:19:13.792 [W] [client/control.go:172] [a5ff] [buildbox-ssh] start error: port already used": ("conflict", "buildbox-ssh"),
        "2026-12-15 14:19:13.792 [W] [client/control.go:172] [a5ff] [buildbox-ssh] start error: port not allowed": ("conflict", "buildbox-ssh"),
        "2026-12-15 14:19:13.792 [W] [client/control.go:172] [a5ff] [buildbox-ssh] start error: proxy [buildbox-ssh] already exists": ("error", "buildbox-ssh"),
        "2026-12-15 14:19:13.792 [I] [client/service.go:312] try to connect to server...": None,
    }

    def test_frpc_lines_are_classified(self):
        for line, expected in self.LINES.items():
            with self.subTest(line=line):
                self.assertEqual(wfh_linux.classify(line), expected)

    def test_daemon_moves_to_next_port_on_conflict_and_remembers_success(self):
        with tempfile.TemporaryDirectory() as temp:
            daemon = wfh_linux.Daemon(Path(temp) / "wfh.json", Path(temp) / "state")
            daemon.status = {"proxies": {"m-ssh": {"remote_port": 6000, "status": "starting"}}}
            conflict = "[x] [m-ssh] start error: port already used"
            with patch.object(wfh_linux, "log"):
                self.assertEqual(daemon.handle(conflict, {"m-ssh": 6000}), "conflict")
            self.assertIn(6000, daemon.allocator.blocked["m-ssh"])
            self.assertIsNone(daemon.handle("[x] [m-ssh] start proxy success", {"m-ssh": 6001}))
            state = json.loads((Path(temp) / "state" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["ports"], {"m-ssh": 6001})
            with patch.object(wfh_linux, "log"):
                daemon.handle("connect to server error: token in login doesn't match", {})
            self.assertEqual(daemon.status["login"], "token mismatch")


class InstallHelperTests(unittest.TestCase):
    def test_archive_name_and_checksum_lookup(self):
        self.assertEqual(wfh_linux.frp_archive("0.71.0", "x86_64"), "frp_0.71.0_linux_amd64")
        self.assertEqual(wfh_linux.frp_archive("0.71.0", "aarch64"), "frp_0.71.0_linux_arm64")
        digest = "a" * 64
        checksums = f"{'b' * 64}  frp_0.71.0_linux_arm64.tar.gz\n{digest}  frp_0.71.0_linux_amd64.tar.gz\n"
        self.assertEqual(wfh_linux.expected_sha256(checksums, "frp_0.71.0_linux_amd64.tar.gz"), digest)
        self.assertIsNone(wfh_linux.expected_sha256(checksums, "frp_0.71.0_linux_386.tar.gz"))

    def test_unit_runs_the_installed_script(self):
        text = wfh_linux.unit_text("/usr/bin/python3", "/home/u/.local/share/wfh/wfh_linux.py")
        self.assertIn("ExecStart=/usr/bin/python3 /home/u/.local/share/wfh/wfh_linux.py run", text)
        self.assertIn("Restart=always", text)
        self.assertIn("WantedBy=default.target", text)


class WfhReadsLinuxAnnotationsTests(unittest.TestCase):
    def test_advertised_ssh_user_is_used_unless_overridden_here(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_request = Mock(side_effect=[[], {"proxies": [{
            "name": "buildbox-ssh", "status": "online",
            "conf": {"remotePort": 6005, "annotations": {"service": "SSH", "hostname": "buildbox",
                                                         "platform": "linux", "ssh_user": "dev"}}}]}])
        item = inventory.clients()[0]
        self.assertEqual((item["service"], item["hostname"], item["ssh_user"], item["platform"]),
                         ("SSH", "buildbox", "dev", "linux"))
        self.assertEqual(frp_ui.resolve_ssh_user({}, item), "dev")
        self.assertEqual(frp_ui.resolve_ssh_user({"ssh_users": {"buildbox-ssh": "build"}}, item), "build")

    def test_invalid_advertised_user_is_ignored(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_request = Mock(side_effect=[[], {"proxies": [{
            "name": "x-ssh", "status": "online", "conf": {"remotePort": 6005, "annotations": {"ssh_user": "a b;rm"}}}]}])
        self.assertNotIn("ssh_user", inventory.clients()[0])


if __name__ == "__main__":
    unittest.main()
