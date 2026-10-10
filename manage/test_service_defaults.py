import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frp_ui
from file_sharing import validate_files


class ServiceDefaultsTests(unittest.TestCase):
    def config(self):
        return {"remote_server": {"ssh_host": "server"}, "local_client": {
            "server_addr": "server", "server_port": 7000, "token": "test-token"}}

    @patch("frp_ui.save_config")
    @patch("frp_ui.socket.gethostname", return_value="MY-PC")
    def test_defaults_are_complete_and_saved_once(self, hostname, save):
        config = frp_ui.initialize_service_defaults(self.config())
        local = frp_ui.validated_local_client(config)
        ssh = frp_ui.validated_extra_proxies(config)[0]
        self.assertEqual((local["name"], local["remote_port_range"]), ("MY-PC-RDP", (63380, 63390)))
        self.assertEqual((ssh["name"], ssh["remote_port_range"]), ("MY-PC-SSH", (6000, 6010)))
        self.assertEqual(config["files"]["shares"][0]["path"], str(Path.home() / "WFH-Share"))
        original = copy.deepcopy(config)
        frp_ui.initialize_service_defaults(config)
        self.assertEqual(config, original)
        save.assert_called_once()

    @patch("frp_ui.save_config")
    def test_custom_settings_and_disabled_services_survive(self, save):
        config = self.config()
        config["local_client"].update(name="custom", enabled=False, remote_port_range=[6200, 6205])
        config["extra_proxies"] = [{"name": "custom-ssh", "remote_port": 6020}]
        config["files"] = {"auto_start": False, "shares": [{"name": "custom"}]}
        frp_ui.initialize_service_defaults(config)
        self.assertEqual(config["local_client"]["name"], "custom")
        self.assertFalse(config["local_client"]["enabled"])
        self.assertEqual(config["local_client"]["remote_port_range"], [6200, 6205])
        self.assertEqual(len(config["extra_proxies"]), 1)
        self.assertFalse(config["files"]["auto_start"])
        config["extra_proxies"] = []
        config["files"]["shares"] = []
        frp_ui.initialize_service_defaults(config)
        self.assertEqual(config["extra_proxies"], [])
        self.assertEqual(config["files"]["shares"], [])

    @patch("frp_ui.save_config")
    @patch("frp_ui.RemoteServer.used_ports", return_value={6000, 6001})
    def test_ssh_allocation_retries_conflicts_without_changing_rdp(self, used, save):
        config = frp_ui.initialize_service_defaults(self.config())
        config["local_client"]["remote_port"] = 63385
        daemon = frp_ui.FrpcDaemon(config, lambda _: None, run_monitor=False)
        proxy = daemon.allocated_extra_proxies()[0]
        self.assertEqual(proxy["remote_port"], 6002)
        daemon.extra_blocked_ports[proxy["name"]].add(6002)
        self.assertEqual(daemon.allocated_extra_proxies()[0]["remote_port"], 6003)
        self.assertEqual(config["local_client"]["remote_port"], 63385)
        used.return_value = set(range(6000, 6011))
        with self.assertRaisesRegex(RuntimeError, "6000-6010"):
            daemon.allocated_extra_proxies()

    def test_disabled_ssh_does_not_require_a_remote_port(self):
        self.assertEqual(frp_ui.validated_extra_proxies({"extra_proxies": [
            {"name": "auto", "service": "SSH", "enabled": False}]}), [])

    @patch("frp_ui.save_config")
    def test_new_share_path_validation_is_read_only_and_protects_config(self, save):
        config = frp_ui.initialize_service_defaults(self.config())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "shared"
            config["files"]["shares"][0]["path"] = str(folder)
            validate_files(config, root)
            self.assertFalse(folder.exists())
            config["files"]["shares"][0]["path"] = str(root / "config")
            with self.assertRaisesRegex(ValueError, "overlaps"):
                validate_files(config, root)


if __name__ == "__main__":
    unittest.main()
