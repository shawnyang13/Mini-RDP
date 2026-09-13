import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import frp_ui


class CommandTests(unittest.TestCase):
    def test_version_output_is_normalized(self):
        self.assertEqual(frp_ui.normalize_version("frpc version 0.71.0\n"), "0.71.0")

    def test_update_summary_names_outdated_component(self):
        self.assertEqual(
            frp_ui.update_summary("0.70.0", "0.71.0", "0.71.0", "0.71.0"),
            "Update available for frps: v0.71.0    pinned v0.71.0",
        )

    def test_update_summary_reports_version_mismatch(self):
        self.assertEqual(
            frp_ui.update_summary("0.72.0", "0.71.0", "0.71.0", "0.71.0"),
            "Version mismatch: frps v0.72.0, frpc v0.71.0    pinned v0.71.0",
        )

    def test_config_directory_takes_priority_with_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "config" / "frp-ui.config.json"
            legacy_path = root / "frp-ui.config.json"
            with (
                patch.object(frp_ui, "CONFIG_PATH", config_path),
                patch.object(frp_ui, "LEGACY_CONFIG_PATH", legacy_path),
            ):
                self.assertEqual(frp_ui.active_config_path(), config_path)
                legacy_path.write_text("{}", encoding="utf-8")
                self.assertEqual(frp_ui.active_config_path(), legacy_path)
                config_path.parent.mkdir()
                config_path.write_text("{}", encoding="utf-8")
                self.assertEqual(frp_ui.active_config_path(), config_path)

    def test_incomplete_config_cannot_replace_private_config(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            frp_ui.save_config({"local_client": {"remote_port": 63380}})

    def test_relative_paths_resolve_from_project_directory(self):
        self.assertEqual(
            frp_ui.resolve_path(r".\runtime\frpc-ui.toml"),
            frp_ui.PROJECT_DIR / "runtime" / "frpc-ui.toml",
        )

    @patch("frp_ui.subprocess.run")
    def test_none_output_is_treated_as_empty(self, run):
        run.return_value = Mock(returncode=1, stdout=None, stderr=None)

        self.assertEqual(frp_ui.run_command(["test"]), (1, "", ""))

    @patch("frp_ui.subprocess.run")
    def test_timeout_is_returned_as_an_error(self, run):
        run.side_effect = subprocess.TimeoutExpired(["test"], 3)

        code, stdout, stderr = frp_ui.run_command(["test"], timeout=3)

        self.assertEqual(code, 124)
        self.assertEqual(stdout, "")
        self.assertIn("timed out", stderr)


class DaemonMonitorTests(unittest.TestCase):
    def manager(self):
        return frp_ui.FrpcDaemon({}, lambda _: None, persist_allocations=False, run_monitor=False)

    def test_write_config_includes_extra_tcp_proxy(self):
        config = {
            "local_client": {
                "name": "jupitor-rdp",
                "server_addr": "example.test",
                "server_port": 7000,
                "token": "secret",
                "local_port": 3389,
                "auto_allocate_remote_port": False,
                "remote_port": 63380,
                "frpc_path": sys.executable,
                "config_path": ".\\runtime\\frpc-ui.toml",
                "log_path": ".\\runtime\\frpc-ui.log",
            },
            "extra_proxies": [
                {
                    "name": "jupitor-wsl-ssh",
                    "type": "tcp",
                    "local_ip": "127.0.0.1",
                    "local_port": 22,
                    "remote_port": 6000,
                }
            ],
        }
        manager = frp_ui.FrpcDaemon(config, lambda _: None, persist_allocations=False, run_monitor=False)

        with patch("frp_ui.resolve_path") as resolve:
            config_path = Mock()
            config_path.parent.mkdir = Mock()
            config_path.write_text = Mock()
            log_path = Mock()
            log_path.parent.mkdir = Mock()
            resolve.side_effect = [config_path, log_path]
            manager.write_config()

        content = config_path.write_text.call_args.args[0]
        self.assertIn('name = "jupitor-wsl-ssh"', content)
        self.assertIn("localPort = 22", content)
        self.assertIn("remotePort = 6000", content)

    def test_extra_proxy_validation_reports_its_json_path(self):
        with self.assertRaisesRegex(ValueError, r"extra_proxies\[0\]\.remote_port"):
            frp_ui.validated_extra_proxies(
                {
                    "extra_proxies": [
                        {
                            "name": "win-a-wsl-ssh",
                            "local_port": 22,
                        }
                    ]
                }
            )

    def test_existing_frpc_is_adopted_without_duplicate_launch(self):
        manager = self.manager()
        manager.enabled = True
        manager.process_snapshot = Mock(return_value=[{"ProcessId": 42, "CommandLine": "frpc.exe"}])
        manager._launch = Mock()

        manager._monitor_once()

        manager._launch.assert_not_called()

    def test_missing_frpc_is_launched(self):
        manager = self.manager()
        manager.enabled = True
        manager.process_snapshot = Mock(return_value=[])
        manager._launch = Mock(return_value=None)

        manager._monitor_once()

        manager._launch.assert_called_once_with()

    def test_process_snapshot_can_be_reused(self):
        manager = self.manager()
        manager.process_snapshot = Mock(side_effect=AssertionError("unexpected process scan"))
        processes = [{"ProcessId": 42, "CommandLine": "frpc.exe"}]

        self.assertTrue(manager.is_running(processes))
        manager.process_snapshot.assert_not_called()

    @patch("frp_ui.run_command")
    def test_process_stop_succeeds_without_elevation(self, run):
        run.return_value = (0, "stopped", "")
        manager = self.manager()

        self.assertEqual(manager.terminate_pid(42, allow_elevation=True), "")
        self.assertEqual(run.call_count, 1)

    @patch("frp_ui.run_command")
    def test_process_stop_retries_with_elevation(self, run):
        run.side_effect = [(1, "", "Access is denied"), (0, "", "")]
        manager = self.manager()

        self.assertEqual(manager.terminate_pid(42, allow_elevation=True), "")
        self.assertEqual(run.call_count, 2)
        self.assertIn("Start-Process", run.call_args_list[1].args[0][-1])

    @patch("frp_ui.RemoteServer.used_ports", return_value=set())
    @patch("frp_ui.validated_local_client")
    def test_failed_port_pool_is_retried(self, validated, _used_ports):
        validated.return_value = {
            "auto_allocate_remote_port": True,
            "remote_port_range": (63380, 63381),
        }
        manager = self.manager()
        manager.blocked_ports = {63380, 63381}

        port = manager.allocate_remote_port()

        self.assertEqual(port, 63380)
        self.assertEqual(manager.blocked_ports, set())

    @patch("frp_ui.load_config")
    @patch("frp_ui.subprocess.Popen")
    @patch("frp_ui.RemoteServer.used_ports", return_value=set())
    def test_blocked_persisted_port_forces_reallocation(self, _used_ports, popen, load_config):
        config = {
            "local_client": {
                "name": "jupitor-rdp",
                "server_addr": "127.0.0.1",
                "server_port": 7000,
                "token": "token",
                "local_port": 3389,
                "auto_allocate_remote_port": True,
                "remote_port_range": [63380, 63381],
                "remote_port": 63380,
                "frpc_path": sys.executable,
                "config_path": ".\\runtime\\frpc-ui.toml",
                "log_path": ".\\runtime\\frpc-ui.log",
            }
        }
        load_config.return_value = config
        process = Mock(pid=42)
        process.poll.return_value = None
        popen.return_value = process
        manager = frp_ui.FrpcDaemon(config, lambda _: None, persist_allocations=False, run_monitor=False)
        manager.run_monitor = True
        manager.blocked_ports = {63380}
        manager.write_config = Mock(return_value="frpc-ui.toml")
        manager.managed_pids = Mock(return_value=[])
        manager.is_remote_port_active = Mock(return_value=True)

        launched = manager._launch()

        self.assertIs(launched, process)
        self.assertEqual(config["local_client"]["remote_port"], 63381)

    @patch("frp_ui.validated_local_client", return_value={"name": "jupitor-rdp"})
    @patch("frp_ui.parse_frpc_config")
    def test_local_identity_keeps_legacy_and_managed_names(self, parse_config, _validated):
        parse_config.side_effect = [{"name": "win-a-rdp"}, {"name": "jupitor-rdp"}]
        manager = frp_ui.FrpcDaemon(
            {"local_client": {"aliases": ["old-name"], "config_path": ".\\runtime\\frpc-ui.toml"}},
            lambda _: None,
            persist_allocations=False,
            run_monitor=False,
        )

        names, preferred = manager.local_identity()

        self.assertEqual(names, {"old-name", "win-a-rdp", "jupitor-rdp"})
        self.assertEqual(preferred, "win-a-rdp")


class ClientInventoryTests(unittest.TestCase):
    def setUp(self):
        self.inventory = frp_ui.ClientInventory(
            {
                "frps_dashboard": {"enabled": False},
                "known_clients": [
                    {"name": "win-a-rdp", "remote_port": 63389},
                    {"name": "win-b-rdp", "remote_port": 63390},
                ],
            }
        )

    def test_only_online_known_clients_are_returned(self):
        self.assertEqual(
            self.inventory.clients({63390}),
            [{"name": "win-b-rdp", "remote_port": 63390, "status": "online"}],
        )

    def test_offline_known_clients_are_not_returned(self):
        self.assertEqual(self.inventory.clients(set()), [])

    def test_dashboard_annotations_replace_static_hostname(self):
        self.inventory.config["frps_dashboard"]["enabled"] = True
        self.inventory.config["known_clients"][1]["hostname"] = "WINDOWS-B"
        self.inventory.dashboard_request = Mock(
            return_value={
                "proxies": [
                    {
                        "name": "win-b-rdp",
                        "status": "online",
                        "conf": {
                            "remotePort": 63390,
                            "annotations": {"hostname": "REAL-PC", "client_id": "win-b-rdp"},
                        },
                    }
                ]
            }
        )

        clients = self.inventory.clients({63390})

        self.assertEqual(clients[0]["hostname"], "REAL-PC")

    def test_dashboard_client_id_resolves_reported_hostname(self):
        self.inventory.config["frps_dashboard"]["enabled"] = True

        def dashboard_response(path):
            if path == "/api/clients":
                return [{"clientID": "client-42", "hostname": "TERRE", "clientIP": "192.0.2.20"}]
            return {
                "proxies": [
                    {
                        "name": "win-b-rdp",
                        "status": "online",
                        "clientID": "client-42",
                        "conf": {"remotePort": 63390},
                    }
                ]
            }

        self.inventory.dashboard_request = Mock(side_effect=dashboard_response)

        clients = self.inventory.clients({63390})

        self.assertEqual(clients[0]["hostname"], "TERRE")
        self.assertEqual(clients[0]["client_ip"], "192.0.2.20")


class RdpSessionTests(unittest.TestCase):
    def test_no_active_session_message(self):
        self.assertEqual(
            frp_ui.format_rdp_session_status([]),
            "Not currently controlled through RDP",
        )

    def test_client_name_address_and_user_are_displayed(self):
        text = frp_ui.format_rdp_session_status(
            [
                {
                    "client_name": "OPERATOR-PC",
                    "client_address": "192.0.2.10",
                    "username": "DOMAIN\\alice",
                }
            ]
        )

        self.assertEqual(text, "RDP active: OPERATOR-PC (192.0.2.10) -> DOMAIN\\alice")


if __name__ == "__main__":
    unittest.main()
