import copy
import unittest
from unittest.mock import Mock, patch

import frp_ui


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.config = {"files": {"shares": [{"name": "docs"}]}}
        self.manager = Mock()
        self.manager.is_running.return_value = False
        for name, value in (("frp_daemon_processes", Mock(return_value=[{"ProcessId": 1}])),
                            ("FileManager", Mock(return_value=self.manager)),
                            ("maintain_wsl_services", Mock()), ("daemon_log", Mock())):
            patcher = patch.object(frp_ui, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.clock = patch("frp_ui.time.monotonic", return_value=100)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.supervisor = frp_ui.ServiceSupervisor()

    def test_file_daemon_is_recovered_while_rdp_daemon_is_still_running(self):
        self.supervisor.tick(self.config)
        self.manager.start.assert_called_once()
        self.manager.start.reset_mock()
        self.now.return_value = 120
        self.supervisor.tick(self.config)
        self.manager.start.assert_called_once()

    def test_dependency_failure_retries_without_stopping_rdp(self):
        self.manager.start.side_effect = ValueError("WinFsp missing")
        self.supervisor.tick(self.config)
        self.now.return_value = 105
        self.supervisor.tick(self.config)
        self.assertEqual(self.manager.start.call_count, 1)
        self.now.return_value = 116
        self.supervisor.tick(self.config)
        self.assertEqual(self.manager.start.call_count, 2)

    def test_saved_file_changes_drain_before_restart(self):
        self.manager.is_running.return_value = True
        self.manager.status.return_value = {"state": "running", "config_signature": "old-settings"}
        self.supervisor.tick(self.config)
        self.manager.stop.assert_called_once()
        self.manager.start.assert_not_called()
        self.manager.status.return_value = {"state": "draining"}
        self.supervisor.tick(self.config)
        self.manager.stop.assert_called_once()
        self.manager.is_running.return_value = False
        self.supervisor.tick(self.config)
        self.manager.start.assert_called_once()

    def test_explicit_file_disable_survives_future_checks(self):
        self.config["files"]["auto_start"] = False
        self.supervisor.tick(self.config)
        self.now.return_value = 1000
        self.supervisor.tick(self.config)
        self.manager.start.assert_not_called()

    def test_unchanged_file_configuration_does_not_restart(self):
        self.manager.is_running.return_value = True
        self.manager.status.return_value = {"state": "running", "config_signature": frp_ui.file_settings_signature(self.config)}
        self.supervisor.tick(self.config)
        self.manager.stop.assert_not_called()

    @patch("frp_ui.threading.Thread")
    @patch("frp_ui.subprocess.Popen")
    def test_missing_rdp_daemon_is_restarted_independently(self, popen, thread):
        frp_ui.frp_daemon_processes.return_value = []
        self.supervisor.tick(self.config)
        self.assertIn("--daemon", popen.call_args.args[0])
        self.manager.start.assert_called_once()


class PersistentTunnelTests(unittest.TestCase):
    def test_source_and_packaged_services_have_independent_mutexes(self):
        from pathlib import Path
        with patch.object(frp_ui, "PROJECT_DIR", Path("source")):
            source = frp_ui.service_mutex_name("Daemon")
        with patch.object(frp_ui, "PROJECT_DIR", Path("package/dist")):
            self.assertNotEqual(source, frp_ui.service_mutex_name("Daemon"))
            self.assertNotEqual(frp_ui.service_mutex_name("Daemon"), frp_ui.service_mutex_name("Supervisor"))

    @patch("frp_ui.threading.Thread")
    @patch("frp_ui.subprocess.Popen")
    @patch("frp_ui.frp_supervisor_processes")
    @patch("frp_ui.frp_daemon_processes", return_value=[{"ProcessId": 123}])
    def test_button_restarts_only_tunnel_daemon_and_its_owned_frpc(self, processes, supervisors, popen, thread):
        daemon = frp_ui.FrpcDaemon(self.config(), Mock(), run_monitor=False)
        daemon.managed_pids = Mock(return_value=[456])
        daemon.terminate_pid = Mock(return_value="")
        daemon.restart_tunnel_daemon()
        self.assertEqual([call.args[0] for call in daemon.terminate_pid.call_args_list], [123, 456])
        supervisors.assert_not_called()
        self.assertIn("--daemon", popen.call_args.args[0])

    def test_disabled_cold_start_stops_leftover_owned_frpc(self):
        daemon = frp_ui.FrpcDaemon(self.config(), Mock(), run_monitor=False)
        daemon.managed_pids = Mock(return_value=[456])
        daemon.terminate_pid = Mock(return_value="")
        daemon._launch = Mock()
        daemon._monitor_once()
        daemon.terminate_pid.assert_called_once_with(456, allow_elevation=False)
        daemon._launch.assert_not_called()

    def config(self):
        return {"local_client": {"name": "pc-rdp", "server_addr": "server.test", "server_port": 7000,
                                 "token": "test", "local_port": 3389, "remote_port": 63380,
                                 "auto_allocate_remote_port": True, "remote_port_range": [63380, 63390]},
                "extra_proxies": [{"name": "pc-ssh", "local_port": 22, "remote_port": 6000}]}

    def test_saved_ssh_changes_restart_owned_tunnel_and_preserve_rdp_port(self):
        config = self.config()
        daemon = frp_ui.FrpcDaemon(config, Mock(), run_monitor=False)
        daemon.process = Mock()
        daemon.stop_process = Mock()
        daemon.managed_pids = Mock(return_value=[])
        fresh = copy.deepcopy(config)
        fresh["extra_proxies"][0]["remote_port"] = 6001
        with patch("frp_ui.load_config", return_value=fresh):
            daemon.reload_service_settings()
        daemon.stop_process.assert_called_once()
        self.assertEqual(daemon.config["extra_proxies"][0]["remote_port"], 6001)
        self.assertEqual(daemon.config["local_client"]["remote_port"], 63380)
        self.assertFalse(daemon.allocate_on_next_launch)

    def test_invalid_saved_config_does_not_interrupt_working_process(self):
        config = self.config()
        daemon = frp_ui.FrpcDaemon(config, Mock(), run_monitor=False)
        daemon.stop_process = Mock()
        fresh = copy.deepcopy(config)
        fresh["extra_proxies"][0]["remote_port"] = "invalid"
        with patch("frp_ui.load_config", return_value=fresh), self.assertRaises(ValueError):
            daemon.reload_service_settings()
        daemon.stop_process.assert_not_called()

    def test_process_failure_keeps_allocated_port(self):
        daemon = frp_ui.FrpcDaemon(self.config(), Mock(), run_monitor=False)
        daemon.enabled = True
        daemon.process = Mock(returncode=1)
        daemon.process.poll.return_value = 1
        daemon.process_snapshot = Mock(return_value=[])
        daemon.managed_pids = Mock(return_value=[])
        daemon._launch = Mock(return_value=Mock())
        daemon._monitor_once()
        daemon._launch.assert_called_once()
        self.assertEqual(daemon.config["local_client"]["remote_port"], 63380)
        self.assertFalse(daemon.allocate_on_next_launch)

    def test_wsl_ssh_is_restarted_only_when_inactive(self):
        config = {"startup": {"wsl_distribution": "Ubuntu", "wsl_services": ["ssh.socket"]}}
        with patch("frp_ui.run_command", return_value=(0, "", "")), patch("frp_ui.start_wsl_services") as start:
            frp_ui.maintain_wsl_services(config)
            start.assert_not_called()
        with patch("frp_ui.run_command", return_value=(3, "", "")), patch("frp_ui.start_wsl_services") as start:
            frp_ui.maintain_wsl_services(config)
            start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
