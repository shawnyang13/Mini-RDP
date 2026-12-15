import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import frp_ui


class OpenExistingSessionTests(unittest.TestCase):
    def record(self, role, pid=123):
        return {"role": role, "root": os.path.normcase(str(frp_ui.PROJECT_DIR.resolve())), "pid": pid}

    def test_existing_window_is_activated_without_launching_another(self):
        with patch.object(frp_ui, "activate_existing_ui", return_value=True) as activate, \
                patch.object(frp_ui.subprocess, "Popen") as launch:
            frp_ui.open_existing_session([self.record("daemon", 122), self.record("ui")])
        activate.assert_called_once_with([123])
        launch.assert_not_called()

    def test_window_still_starting_is_retried(self):
        with patch.object(frp_ui, "activate_existing_ui", side_effect=[False, True]) as activate, \
                patch.object(frp_ui.time, "sleep"):
            frp_ui.open_existing_session([self.record("ui")])
        self.assertEqual(activate.call_count, 2)

    def test_background_only_launches_owners_ui_without_service_flags(self):
        owner = self.record("supervisor")
        command = [str(frp_ui.PROJECT_DIR / "WFH.exe")]
        with patch.object(frp_ui, "existing_ui_command", return_value=command) as resolve, \
                patch.object(frp_ui.subprocess, "Popen") as launch:
            frp_ui.open_existing_session([owner])
        resolve.assert_called_once_with(owner)
        self.assertEqual(launch.call_args.args, (command,))
        self.assertEqual(launch.call_args.kwargs["cwd"], owner["root"])
        self.assertEqual(launch.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_foreign_directory_never_activates_or_launches_its_ui(self):
        records = [{"role": "ui", "root": "C:/Other WFH", "pid": 456},
                   {"role": "supervisor", "root": "C:/Other WFH", "pid": 457}]
        with patch.object(frp_ui, "activate_existing_ui") as activate, \
                patch.object(frp_ui.subprocess, "Popen") as launch:
            with self.assertRaises(RuntimeError):
                frp_ui.open_existing_session(records)
        activate.assert_not_called()
        launch.assert_not_called()

    def test_ui_startup_conflict_routes_to_owner_without_close_prompt(self):
        records = [self.record("ui")]
        with patch.object(frp_ui.sys, "argv", ["WFH"]), \
                patch.object(frp_ui, "InstanceSession") as session, \
                patch.object(frp_ui, "open_existing_session") as reopen, \
                patch.object(frp_ui, "run_application") as run, \
                patch.object(frp_ui.messagebox, "showinfo") as prompt:
            session.return_value.__enter__.side_effect = frp_ui.InstanceBusy("busy", records)
            frp_ui.main()
        reopen.assert_called_once_with(records)
        run.assert_not_called()
        prompt.assert_not_called()


class CommandTests(unittest.TestCase):
    def test_frozen_installation_never_falls_back_to_root_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "frp-ui.config.json"
            legacy.write_text('{"source": "legacy"}', encoding="utf-8")
            expected = root / "config" / "frp-ui.config.json"
            with patch.object(frp_ui, "FROZEN", True), \
                    patch.object(frp_ui, "CONFIG_PATH", expected), \
                    patch.object(frp_ui, "LEGACY_CONFIG_PATH", legacy):
                self.assertEqual(frp_ui.active_config_path(), expected)

    def test_frozen_paths_use_executable_directory_not_source_or_extraction_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "installation" / "WFH.exe"
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(executable)), \
                    patch.object(sys, "_MEIPASS", str(Path(directory) / "unpacked"), create=True):
                namespace = runpy.run_path(str(Path(frp_ui.__file__)), run_name="path_test")
            expected = executable.parent / "config" / "frp-ui.config.json"
            self.assertEqual(namespace["PROJECT_DIR"], executable.parent)
            self.assertEqual(namespace["active_config_path"](), expected)

    def test_frozen_application_command_runs_the_exe_directly(self):
        with patch("frp_ui.FROZEN", True), patch("frp_ui.sys.executable", r"C:\Apps\WFH.exe"):
            command = frp_ui.application_command("--daemon")

        self.assertEqual(command, [r"C:\Apps\WFH.exe", "--daemon"])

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

    def test_failed_atomic_replace_preserves_original_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("original", encoding="utf-8")
            with patch("frp_ui.os.replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    frp_ui.atomic_write_text(path, "replacement")
            self.assertEqual(path.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(Path(directory).iterdir()), [path])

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


class AboutInfoTests(unittest.TestCase):
    def test_relay_summary_lists_relay_without_secrets(self):
        config = {
            "remote_server": {"ssh_host": "relay.test", "ssh_port": 2222, "ssh_user": "ops",
                              "service_name": "frps", "frps_config_path": "/etc/frp/frps.toml"},
            "local_client": {"server_addr": "203.0.113.5", "server_port": 7000, "token": "secret-token"},
            "frps_dashboard": {"enabled": True, "access": "ssh", "url": "http://127.0.0.1:5000", "password": "pw"},
        }
        summary = frp_ui.relay_summary(config)
        self.assertEqual(summary["address"], "203.0.113.5:7000")
        self.assertEqual(summary["ssh"], "ops@relay.test:2222")
        self.assertIn("http://127.0.0.1:5000", summary["dashboard"])
        self.assertNotIn("secret-token", json.dumps(summary, ensure_ascii=False))
        self.assertNotIn('"pw"', json.dumps(summary, ensure_ascii=False))

    def test_relay_summary_ignores_placeholders(self):
        config = json.loads(frp_ui.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
        summary = frp_ui.relay_summary(config)
        self.assertEqual(summary["address"], "未设置")
        self.assertEqual(summary["ssh"], "未设置")

    def test_version_text_uses_build_stamp_or_marks_source_run(self):
        built = {"version": "1.0.0", "commit": "abc1234", "built": "2026-12-15 16:12", "source": False}
        self.assertEqual(frp_ui.app_version_text(built), "v1.0.0 · commit abc1234 · 构建于 2026-12-15 16:12")
        source = {"version": "1.0.0", "commit": "abc1234-dirty", "built": "", "source": True}
        self.assertEqual(frp_ui.app_version_text(source), "v1.0.0 · commit abc1234-dirty · 源码运行")

    def test_build_info_file_is_read(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "wfh-build.json"
            path.write_text(json.dumps({"commit": "def5678", "built": "2026-12-15 17:00"}), encoding="utf-8")
            with patch.object(frp_ui, "BUILD_INFO_FILE", path), patch.object(frp_ui, "BUILD_INFO", None):
                info = frp_ui.app_build_info()
        self.assertEqual((info["commit"], info["built"]), ("def5678", "2026-12-15 17:00"))


class StartupManagerTests(unittest.TestCase):
    def manager(self):
        return frp_ui.StartupManager({"startup": {"name": "FRP Windows frpc Daemon"}})

    def test_legacy_config_name_migrates_to_frpc_daemon_name(self):
        manager = frp_ui.StartupManager({"startup": {"name": "FRP Windows UI Daemon"}})

        self.assertEqual(manager.task_name(), "FRP Windows frpc Daemon")

    def test_scheduled_task_reports_failure_restart(self):
        manager = self.manager()
        manager._task_info = Mock(
            return_value={"state": "Running", "enabled": True, "restart_count": 999, "restart_interval": "PT1M"}
        )
        manager._registry_entry = Mock(return_value="")

        self.assertEqual(
            manager.details(),
            {
                "status": "enabled",
                "restart": "enabled",
                "entry": manager.task_name(),
            },
        )

    def test_running_task_can_have_sign_in_startup_disabled(self):
        manager = self.manager()
        manager._task_info = Mock(
            return_value={"state": "Running", "enabled": False, "restart_count": 999, "restart_interval": "PT1M"}
        )
        manager._registry_entry = Mock(return_value="")

        details = manager.details()

        self.assertEqual(details["status"], "disabled")
        self.assertEqual(details["restart"], "enabled")

    def test_legacy_run_entry_has_no_failure_restart(self):
        manager = self.manager()
        manager._task_info = Mock(return_value=None)
        manager._registry_entry = Mock(return_value="FRP Windows UI Daemon")

        self.assertEqual(
            manager.details(),
            {
                "status": "enabled (legacy Run entry)",
                "restart": "disabled",
                "entry": "FRP Windows UI Daemon",
            },
        )

    def test_enable_registers_and_starts_resilient_task(self):
        manager = self.manager()
        manager._powershell = Mock(side_effect=[(0, "", ""), (0, "", "")])
        manager._delete_registry_entries = Mock(return_value=[])

        with patch("frp_ui.frp_supervisor_processes", return_value=[]):
            code, stdout, stderr = manager.enable()

        self.assertEqual(code, 0)
        self.assertIn("automatic restart", stdout)
        self.assertEqual(stderr, "")
        registration_script = manager._powershell.call_args_list[0].args[0]
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", registration_script)
        self.assertIn("-RestartCount 999", registration_script)
        self.assertIn("-RestartInterval (New-TimeSpan -Minutes 1)", registration_script)
        self.assertIn("-ExecutionTimeLimit (New-TimeSpan -Seconds 0)", registration_script)
        self.assertIn("--supervisor", registration_script)
        self.assertIn("Start-ScheduledTask", manager._powershell.call_args_list[1].args[0])
        manager._delete_registry_entries.assert_called_once_with()

    def test_enable_does_not_restart_running_supervisor(self):
        manager = self.manager()
        manager._powershell = Mock(return_value=(0, "", ""))
        manager._delete_registry_entries = Mock(return_value=[])

        with (
            patch("frp_ui.frp_supervisor_processes", return_value=[{"ProcessId": 51}]),
            patch("frp_ui.frp_daemon_processes", side_effect=AssertionError("daemon must not be stopped")),
        ):
            code, _, _ = manager.enable()

        self.assertEqual(code, 0)
        self.assertEqual(manager._powershell.call_count, 1)

    def test_task_registration_script_parses_with_path_migration(self):
        manager = self.manager()
        manager._powershell = Mock(return_value=(0, "", ""))
        manager._delete_registry_entries = Mock(return_value=[])
        with patch("frp_ui.frp_supervisor_processes", return_value=[{"ProcessId": 51}]):
            manager.enable()
        script = manager._powershell.call_args.args[0]
        self.assertIn("$actionChanged", script)
        self.assertIn("Stop-ScheduledTask", script)
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "$tokens=$null; $parseErrors=$null; "
             "[System.Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), "
             "[ref]$tokens, [ref]$parseErrors) | Out-Null; "
             "if ($parseErrors.Count) { $parseErrors | Out-String | Write-Output; exit 1 }"],
            input=script, text=True, capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_disable_only_disables_task(self):
        manager = self.manager()
        manager._powershell = Mock(return_value=(0, "", ""))
        manager._delete_registry_entries = Mock(return_value=[])

        code, _, _ = manager.disable()

        self.assertEqual(code, 0)
        script = manager._powershell.call_args.args[0]
        self.assertIn("Disable-ScheduledTask", script)
        self.assertNotIn("Unregister-ScheduledTask", script)


class WslStartupTests(unittest.TestCase):
    @patch("frp_ui.daemon_log")
    @patch("frp_ui.run_command", return_value=(0, "", ""))
    def test_configured_wsl_service_is_started(self, run, log):
        config = {
            "startup": {
                "wsl_distribution": "Ubuntu",
                "wsl_services": ["ssh.socket"],
            }
        }

        frp_ui.start_wsl_services(config)

        run.assert_called_once_with(
            ["wsl.exe", "-d", "Ubuntu", "--exec", "systemctl", "start", "ssh.socket"],
            timeout=30,
        )
        self.assertIn("is ready", log.call_args.args[1])

    @patch("frp_ui.run_command")
    def test_unconfigured_wsl_startup_does_nothing(self, run):
        frp_ui.start_wsl_services({"startup": {}})

        run.assert_not_called()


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

        with patch("frp_ui.resolve_path") as resolve, patch("frp_ui.atomic_write_text") as write:
            config_path = Mock()
            config_path.parent.mkdir = Mock()
            log_path = Mock()
            log_path.parent.mkdir = Mock()
            resolve.side_effect = [config_path, log_path]
            manager.write_config()

        content = write.call_args.args[1]
        self.assertIn('name = "jupitor-wsl-ssh"', content)
        self.assertIn("localPort = 22", content)
        self.assertIn("remotePort = 6000", content)
        self.assertIn('service = "SSH"', content)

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
        manager.process_snapshot = Mock(return_value=[self.owned_process(manager)])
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

    @patch("frp_ui.frp_supervisor_processes", return_value=[{"ProcessId": 51}])
    @patch("frp_ui.frp_daemon_processes", return_value=[])
    def test_disconnect_stops_supervisor(self, _daemons, _supervisors):
        manager = self.manager()
        manager.terminate_pid = Mock(return_value="")

        self.assertEqual(manager.stop_background_daemon(), [])

        manager.terminate_pid.assert_called_once_with(51, allow_elevation=False)

    @patch("frp_ui.frp_supervisor_processes", return_value=[])
    @patch("frp_ui.frp_daemon_processes", return_value=[])
    @patch("frp_ui.StartupManager.start_task", return_value=(0, "", ""))
    @patch(
        "frp_ui.StartupManager._task_info",
        return_value={"state": "Ready", "restart_count": 999, "restart_interval": "PT1M"},
    )
    @patch("frp_ui.subprocess.Popen")
    def test_connect_restarts_registered_supervisor(
        self,
        popen,
        _task_info,
        start_task,
        _daemons,
        _supervisors,
    ):
        manager = self.manager()

        manager.start_background_daemon()

        start_task.assert_called_once_with()
        popen.assert_not_called()

    def test_process_snapshot_can_be_reused(self):
        manager = self.manager()
        manager.process_snapshot = Mock(side_effect=AssertionError("unexpected process scan"))
        processes = [self.owned_process(manager)]

        self.assertTrue(manager.is_running(processes))
        manager.process_snapshot.assert_not_called()

    def owned_process(self, manager):
        return {"ProcessId": 42, "ExecutablePath": r"C:\Program Files\frp\frpc.exe",
                "CommandLine": f'frpc.exe -c "{manager.config_path()}"'}

    def test_other_instance_does_not_prevent_launch_or_report_running(self):
        manager = self.manager()
        other = self.owned_process(manager)
        manager.process_snapshot = Mock(return_value=[other])
        manager.enabled = True
        manager._launch = Mock(return_value=None)
        # An exact config argument is required; a different path is unrelated.
        other["CommandLine"] = f'frpc.exe -c "{manager.config_path()}.other"'
        self.assertFalse(manager.is_running())
        manager._monitor_once()
        manager._launch.assert_called_once()

    def test_disconnect_only_terminates_owned_instance(self):
        manager = self.manager()
        owned = self.owned_process(manager)
        other = dict(owned, ProcessId=99, ExecutablePath=r"C:\Other\frpc.exe")
        manager.stop_background_daemon = Mock(return_value=[])
        manager.process_snapshot = Mock(side_effect=[[owned, other], [other]])
        manager.terminate_pid = Mock(return_value="")
        self.assertEqual(manager.stop(), (True, ""))
        manager.terminate_pid.assert_called_once_with(42, allow_elevation=True)

    def test_missing_executable_metadata_is_not_owned(self):
        manager = self.manager()
        process = self.owned_process(manager)
        process.pop("ExecutablePath")
        self.assertEqual(manager.managed_pids([process]), [])

    def test_config_strings_round_trip_through_toml(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "中文目录"
            config = self.valid_config(root)
            config["local_client"]["name"] = '中文"代理\\名称'
            config["local_client"]["token"] = '引号"反斜杠\\换行\n\t\x7f😀'
            manager = frp_ui.FrpcDaemon(config, lambda _: None, run_monitor=False)
            path = manager.write_config()
            parsed = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["auth"]["token"], config["local_client"]["token"])
            self.assertEqual(parsed["log"]["to"], str(root / "client.log"))
            self.assertEqual(frp_ui.parse_frpc_config(path)["name"], config["local_client"]["name"])
            self.assertFalse(list(root.glob("*.tmp")))

    def valid_config(self, root):
        return {"remote_server": {"ssh_host": "example.test"}, "local_client": {
            "name": "test-rdp", "server_addr": "example.test", "server_port": 7000,
            "token": "secret", "local_port": 3389, "remote_port": 63380,
            "remote_port_range": [63380, 63390], "auto_allocate_remote_port": True,
            "config_path": str(root / "client.toml"), "log_path": str(root / "client.log")}}

    @patch("frp_ui.RemoteServer.used_ports", return_value={63380})
    def test_allocation_does_not_overwrite_new_user_settings(self, _used):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.valid_config(root)
            private = root / "private.json"
            with patch("frp_ui.active_config_path", return_value=private):
                frp_ui.save_config(config)
                manager = frp_ui.FrpcDaemon(config, lambda _: None, run_monitor=False)
                edited = json.loads(private.read_text(encoding="utf-8"))
                edited["local_client"]["token"] = "new-token"
                frp_ui.save_config(edited)
                self.assertEqual(manager.allocate_remote_port(), 63381)
                self.assertEqual(json.loads(private.read_text(encoding="utf-8")), edited)
                restored = frp_ui.FrpcDaemon(edited, lambda _: None, run_monitor=False)
                restored.restore_allocation()
                self.assertEqual(edited["local_client"]["remote_port"], 63381)
                edited["local_client"]["server_addr"] = "different.test"
                edited["local_client"]["remote_port"] = None
                restored.restore_allocation()
                self.assertIsNone(edited["local_client"]["remote_port"])

    @patch("frp_ui.run_command")
    @patch("frp_ui.psutil.wait_procs", return_value=([], []))
    @patch("frp_ui.psutil.Process")
    def test_process_stop_succeeds_without_elevation(self, process, wait, run):
        child = Mock()
        process.return_value.children.return_value = [child]
        manager = self.manager()

        self.assertEqual(manager.terminate_pid(42, allow_elevation=True), "")
        process.return_value.kill.assert_called_once()
        child.kill.assert_called_once()
        run.assert_not_called()

    @patch("frp_ui.run_command")
    @patch("frp_ui.psutil.Process", side_effect=frp_ui.psutil.AccessDenied(42))
    def test_process_stop_retries_with_elevation(self, process, run):
        run.return_value = (0, "", "")
        manager = self.manager()

        self.assertEqual(manager.terminate_pid(42, allow_elevation=True), "")
        self.assertEqual(run.call_count, 1)
        self.assertIn("Start-Process", run.call_args.args[0][-1])

    @patch("frp_ui.run_command")
    @patch("frp_ui.psutil.Process", side_effect=frp_ui.psutil.AccessDenied(42))
    def test_background_controls_report_access_denied_without_elevation(self, process, run):
        self.assertIn("PID 42", self.manager().terminate_pid(42, allow_elevation=False))
        run.assert_not_called()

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
    def test_online_requires_matching_name_port_and_status(self):
        for client in (
            {"name": "other-rdp", "remote_port": 63380, "status": "online"},
            {"name": "mine-rdp", "remote_port": 63381, "status": "online"},
            {"name": "mine-rdp", "remote_port": 63380, "status": "offline"},
            {"name": "mine-rdp", "remote_port": None, "status": "online"},
        ):
            with self.subTest(client=client):
                self.assertFalse(frp_ui.proxy_is_online([client], "mine-rdp", 63380))
        self.assertTrue(frp_ui.proxy_is_online([
            {"name": "mine-rdp", "remote_port": "63380", "status": "online"}
        ], "mine-rdp", 63380))

    def test_dashboard_list_response_is_supported(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_request = Mock(side_effect=[[], [
            {"name": "mine-rdp", "remote_port": 63380, "status": "online"}
        ]])
        self.assertTrue(frp_ui.proxy_is_online(inventory.clients(), "mine-rdp", 63380))

    def setUp(self):
        self.inventory = frp_ui.ClientInventory(
            {
                "frps_dashboard": {"enabled": False},
            }
        )

    def test_disabled_dashboard_returns_no_clients(self):
        self.assertEqual(self.inventory.clients(), [])

    def test_proxy_service_label_distinguishes_ssh_and_rdp(self):
        self.assertEqual(frp_ui.proxy_service_label("terre-wsl-ssh"), "SSH")
        self.assertEqual(frp_ui.proxy_service_label("terre-rdp"), "RDP")
        self.assertEqual(frp_ui.proxy_service_label("custom-tcp"), "TCP")
        self.assertEqual(frp_ui.proxy_service_label("custom", {"service": "api"}), "API")

    def test_dashboard_annotations_replace_static_hostname(self):
        self.inventory.config["frps_dashboard"]["enabled"] = True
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

        clients = self.inventory.clients()

        client = next(item for item in clients if item["name"] == "win-b-rdp")
        self.assertEqual(client["hostname"], "REAL-PC")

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

        clients = self.inventory.clients()

        client = next(item for item in clients if item["name"] == "win-b-rdp")
        self.assertEqual(client["hostname"], "TERRE")
        self.assertEqual(client["client_ip"], "192.0.2.20")

    def test_offline_dashboard_service_is_filtered(self):
        self.inventory.config["frps_dashboard"]["enabled"] = True
        self.inventory.dashboard_request = Mock(
            side_effect=[
                [],
                {
                    "proxies": [
                        {
                            "name": "terre-wsl-ssh",
                            "status": "offline",
                            "conf": {"remotePort": 6001},
                        }
                    ]
                },
            ]
        )

        clients = self.inventory.clients()

        self.assertFalse(any(item["name"] == "terre-wsl-ssh" for item in clients))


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


class ClientListTests(unittest.TestCase):
    @patch("frp_ui.socket.gethostname", return_value="Jupitor")
    def test_own_rdp_and_ssh_are_not_listed(self, _hostname):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.client_list = Mock()
        ui.local_hostname = "jupitor"
        ui.local_proxy_names = {"jupitor-rdp"}
        ui.local_display_name = "jupitor-rdp"
        ui.config = {"extra_proxies": [{"name": "jupitor-wsl-ssh"}]}

        ui.set_clients(
            [
                {
                    "name": "jupitor-rdp",
                    "hostname": "Jupitor",
                    "rdp_verified": True,
                    "remote_port": 63380,
                    "status": "online",
                    "service": "RDP",
                },
                {
                    "name": "jupitor-wsl-ssh",
                    "hostname": "Jupitor",
                    "remote_port": 6000,
                    "status": "online",
                    "service": "SSH",
                },
            ],
            local_active=True,
            profile={"name": "jupitor-rdp", "remote_port": 63380, "rdp_available": True},
            local_running=True,
        )

        # This machine's own RDP and SSH are not connection targets for itself.
        rows = ui.client_list.set_items.call_args.args[0]
        self.assertEqual(rows, [])
        self.assertTrue(ui.local_tunnel_active)

        ui.client_list.reset_mock()
        ui.set_clients(ui.last_clients, True, {"name": "jupitor-rdp"}, False)
        self.assertEqual(ui.client_list.set_items.call_args.args[0], [])
        self.assertFalse(ui.local_tunnel_active)


class NativeProcessTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows process snapshot")
    def test_native_snapshot_finds_current_process(self):
        self.assertIn(os.getpid(), dict(frp_ui.windows_process_names()))

    @patch("frp_ui.windows_process_names", return_value=[(1, "protected.exe"), (2, "FRPC.EXE"), (3, "frpc.exe")])
    @patch("frp_ui.psutil.Process")
    def test_unrelated_processes_are_never_opened_and_exited_process_is_skipped(self, process, names):
        item = Mock()
        item.exe.return_value = r"C:\Program Files\frp\frpc.exe"
        item.cmdline.return_value = [item.exe.return_value, "-c", r"C:\my project\frpc.toml"]
        process.side_effect = [item, frp_ui.psutil.NoSuchProcess(3)]
        with patch("frp_ui.os.name", "nt"):
            records = frp_ui.windows_processes_by_name("frpc.exe")
        self.assertEqual([call.args[0] for call in process.call_args_list], [2, 3])
        self.assertEqual([item["ProcessId"] for item in records], [2])
        self.assertIn('"C:\\my project\\frpc.toml"', records[0]["CommandLine"])


class ServiceActionTests(unittest.TestCase):
    def ui(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.configuration_ready = Mock(return_value=True)
        return ui

    @patch("frp_ui.save_config")
    @patch("frp_ui.validated_extra_proxies")
    @patch("frp_ui.validated_local_client")
    @patch("frp_ui.load_config", return_value={"local_client": {"enabled": False}})
    def test_reconnect_persists_enable_without_killing_file_services(self, load, validate, extras, save):
        ui = self.ui()
        ui.daemon = Mock()
        ui.daemon.is_running.return_value = True
        ui.local_action_lock = threading.Lock()
        ui.post_ui = Mock()
        ui.refresh_async = Mock()
        ui.update_local_text_async = Mock()
        ui.config = {}
        ui.apply_persistent_services = Mock()

        ui._reconnect_local()

        self.assertTrue(save.call_args.args[0]["local_client"]["enabled"])
        self.assertIn("restart_requested_at", save.call_args.args[0]["local_client"])
        ui.apply_persistent_services.assert_called_once()
        ui.daemon.stop.assert_not_called()
        ui.daemon.restart_tunnel_daemon.assert_called_once()
        self.assertFalse(ui.local_tunnel_active)

    def test_stale_refresh_cannot_override_new_button_action(self):
        ui = self.ui()
        ui.local_action_generation = 2
        ui.set_clients = Mock()
        ui.apply_client_snapshot(1, [], True, {}, True)
        ui.set_clients.assert_not_called()
        ui.apply_client_snapshot(2, [], False, {}, False)
        ui.set_clients.assert_called_once()

    def test_stopped_process_overrides_cached_connected_label(self):
        ui = self.ui()
        ui.config = {}
        ui.local_tunnel_active = True
        ui.daemon = Mock()
        ui.daemon.active_profile.return_value = {}
        ui.daemon.is_managed_running.return_value = False
        ui.daemon.is_running.return_value = False
        ui.post_ui = lambda callback: callback()
        ui.apply_client_snapshot = Mock()
        ui._apply_local_text = Mock()
        ui._update_local_text()
        self.assertIn("Local frpc: stopped", ui._apply_local_text.call_args.args[0])

    @patch("frp_ui.save_config")
    @patch("frp_ui.load_config", return_value={"local_client": {"enabled": True}})
    def test_disconnect_applies_saved_config_and_reports_control_failure(self, load, save):
        ui = self.ui()
        ui.config = {}
        ui.local_action_lock = threading.Lock()
        ui.daemon = Mock()
        ui.daemon.restart_tunnel_daemon.side_effect = RuntimeError("access denied")
        ui.log = Mock()
        ui.post_ui = Mock()
        ui.refresh_async = Mock()
        ui._disconnect_local()
        self.assertFalse(save.call_args.args[0]["local_client"]["enabled"])
        self.assertIn("access denied", ui.log.call_args.args[0])
        ui.refresh_async.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class ReviewFixTests(unittest.TestCase):
    def local(self, **extra):
        local = {"name": "host-RDP", "server_addr": "127.0.0.1", "server_port": 7000, "token": "token",
                 "local_port": 3389, "auto_allocate_remote_port": True, "remote_port_range": [63380, 63381],
                 "remote_port": 63380, "frpc_path": sys.executable,
                 "config_path": ".\\runtime\\frpc-ui.toml", "log_path": ".\\runtime\\frpc-ui.log"}
        local.update(extra)
        return local

    def ssh_proxy(self, **extra):
        proxy = {"name": "host-SSH", "service": "SSH", "type": "tcp", "enabled": True,
                 "local_ip": "127.0.0.1", "local_port": 22, "auto_allocate_remote_port": True,
                 "remote_port_range": [6000, 6010], "remote_port": None}
        proxy.update(extra)
        return proxy

    def test_ui_queue_survives_a_failing_callback(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.closed = False
        ui.config = {}
        ui.ui_queue = frp_ui.queue.Queue()
        ui.root = Mock()
        ui.root.winfo_exists.return_value = True
        ui.log_list = Mock()
        ran = []
        ui.post_ui(lambda: {}["missing"])
        ui.post_ui(lambda: ran.append(True))
        with patch.object(frp_ui, "daemon_log"):
            ui.drain_ui_queue()
        self.assertEqual(ran, [True])
        self.assertFalse(ui.closed)
        ui.root.after.assert_called_once()

    def test_proxy_failure_names_are_exact(self):
        tail = "[w] [client/control.go:1] [abc] [host-ssh] start error: port already used\n"
        self.assertEqual(frp_ui.proxy_failure_names(tail, ["host-RDP", "host-SSH"]), ["host-SSH"])
        self.assertIsNone(frp_ui.proxy_failure_names("all good", ["host-RDP"]))
        self.assertEqual(frp_ui.proxy_failure_names("start error: unknown", ["host-RDP"]), [])

    @patch("frp_ui.subprocess.Popen")
    def test_fixed_port_extra_failure_keeps_rdp_port_and_process(self, popen):
        config = {"local_client": self.local(),
                  "extra_proxies": [self.ssh_proxy(auto_allocate_remote_port=False, remote_port=6000)]}
        process = Mock(pid=7)
        process.poll.return_value = None
        popen.return_value = process
        manager = frp_ui.FrpcDaemon(config, lambda _: None, persist_allocations=False, run_monitor=False)
        manager.write_config = Mock(return_value="frpc-ui.toml")
        manager.last_extra_proxies = frp_ui.validated_extra_proxies(config)
        manager.managed_pids = Mock(return_value=[])
        manager.is_remote_port_active = Mock(return_value=False)
        manager.log_lines = Mock(side_effect=[[], ["[host-ssh] start error: port already used"]])
        original_write = manager.write_config

        def write():
            manager.last_extra_proxies = frp_ui.validated_extra_proxies(config)
            return original_write()
        manager.write_config = write
        with patch.object(frp_ui.time, "time", side_effect=[0, 100]), patch.object(frp_ui.time, "sleep"):
            launched = manager._launch()
        self.assertIs(launched, process)
        self.assertEqual(manager.blocked_ports, set())
        self.assertEqual(config["local_client"]["remote_port"], 63380)

    def test_extra_port_lookup_failure_reuses_saved_port(self):
        config = {"local_client": self.local(), "extra_proxies": [self.ssh_proxy()]}
        manager = frp_ui.FrpcDaemon(config, lambda _: None, persist_allocations=False, run_monitor=False)
        manager.extra_allocations["host-SSH"] = 6003
        with patch("frp_ui.RemoteServer.used_ports", side_effect=RuntimeError("SSH 需要密码")):
            proxies = manager.allocated_extra_proxies()
        self.assertEqual([(p["name"], p["remote_port"]) for p in proxies], [("host-SSH", 6003)])

    def test_extra_port_lookup_failure_without_history_skips_only_that_proxy(self):
        config = {"local_client": self.local(), "extra_proxies": [self.ssh_proxy()]}
        manager = frp_ui.FrpcDaemon(config, lambda _: None, persist_allocations=False, run_monitor=False)
        with patch("frp_ui.RemoteServer.used_ports", side_effect=RuntimeError("down")):
            self.assertEqual(manager.allocated_extra_proxies(), [])

    def test_extra_allocations_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"local_client": self.local(config_path=str(Path(directory) / "frpc-ui.toml")),
                      "extra_proxies": [self.ssh_proxy()]}
            first = frp_ui.FrpcDaemon(config, lambda _: None, run_monitor=False)
            with patch("frp_ui.RemoteServer.used_ports", return_value={6000}):
                first.allocated_extra_proxies()
            second = frp_ui.FrpcDaemon(json.loads(json.dumps(config)), lambda _: None, run_monitor=False)
            second.restore_allocation()
            self.assertEqual(second.extra_allocations, {"host-SSH": 6001})
            self.assertEqual(second.config["local_client"]["remote_port"], 63380)

    def test_atomic_write_retries_when_target_is_briefly_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state.json"
            real_replace = os.replace
            calls = []

            def flaky(source, destination):
                calls.append(1)
                if len(calls) < 3:
                    raise PermissionError(5, "Access is denied")
                real_replace(source, destination)
            with patch.object(frp_ui.os, "replace", side_effect=flaky), patch.object(frp_ui.time, "sleep"):
                frp_ui.atomic_write_text(target, "{}")
            self.assertEqual(target.read_text(encoding="utf-8"), "{}")
            self.assertEqual(len(calls), 3)

    def test_background_children_unpack_independently_and_detach(self):
        options = frp_ui.background_popen_options()
        self.assertEqual(options["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        if os.name == "nt":
            self.assertTrue(options["creationflags"] & subprocess.DETACHED_PROCESS)

    def test_disabled_sign_in_startup_is_not_re_enabled(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.config = {"startup": {"enabled": False}}
        ui.configuration_ready = Mock(return_value=True)
        ui.enable_startup = Mock()
        ui.apply_persistent_services()
        ui.enable_startup.assert_not_called()
        ui.apply_persistent_services(force=True)
        ui.enable_startup.assert_called_once()


class BackgroundLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        project = patch.object(frp_ui, "PROJECT_DIR", Path(self.temp.name))
        project.start()
        self.addCleanup(project.stop)

    def test_quit_request_only_addresses_supervisors_started_before_it(self):
        self.assertFalse(frp_ui.background_quit_requested(0))
        request = frp_ui.request_background_quit()
        self.assertTrue(frp_ui.background_quit_requested(request["requested"] - 10))
        self.assertFalse(frp_ui.background_quit_requested(request["requested"] + 1))
        with patch.object(frp_ui.time, "time", return_value=request["requested"] + frp_ui.CONTROL_REQUEST_TTL + 1):
            self.assertFalse(frp_ui.background_quit_requested(0))
        frp_ui.clear_background_request()
        self.assertFalse(frp_ui.background_quit_requested(0))

    def test_supervisor_exits_cleanly_on_quit_request(self):
        with patch.object(frp_ui, "acquire_windows_mutex", return_value=(None, False)), \
                patch.object(frp_ui, "close_windows_handle"), \
                patch.object(frp_ui, "load_background_config", return_value={}), \
                patch.object(frp_ui, "daemon_log") as log, \
                patch.object(frp_ui.ServiceSupervisor, "tick",
                             side_effect=lambda _config: frp_ui.request_background_quit()) as tick, \
                patch.object(frp_ui.time, "sleep"):
            self.assertIsNone(frp_ui.run_supervisor({}))
        tick.assert_called_once()
        self.assertIn("exiting on request", log.call_args.args[1])

    def controller(self):
        return frp_ui.BackgroundController({"local_client": {}}, Mock(), wait=Mock())

    def test_shutdown_asks_supervisor_first_then_stops_files_and_daemon(self):
        state = {"supervisor": [10], "files": [20], "daemon": [30]}
        order = []

        def quit_request():
            order.append("quit")
            state["supervisor"] = []
        def files_stop(force):
            order.append(("files", force))
            state["files"] = []
        killer = Mock()
        killer.managed_pids.return_value = []
        killer.terminate_pid.side_effect = lambda pid, allow_elevation: order.append(("kill", pid)) or ""
        with patch.object(frp_ui, "frp_supervisor_processes", side_effect=lambda: [{"ProcessId": p} for p in state["supervisor"]]), \
                patch.object(frp_ui, "frp_files_processes", side_effect=lambda: [{"ProcessId": p} for p in state["files"]]), \
                patch.object(frp_ui, "frp_daemon_processes", side_effect=lambda: [{"ProcessId": p} for p in state["daemon"]]), \
                patch.object(frp_ui, "request_background_quit", side_effect=quit_request), \
                patch.object(frp_ui, "FrpcDaemon", return_value=killer), \
                patch.object(frp_ui, "FileManager") as manager, \
                patch.object(frp_ui, "StartupManager") as startup:
            manager.return_value.stop.side_effect = files_stop
            killer.terminate_pid.side_effect = lambda pid, allow_elevation: (order.append(("kill", pid)), state["daemon"].clear(), "")[2]
            errors = self.controller().shutdown()
        self.assertEqual(errors, [])
        self.assertEqual(order, ["quit", ("files", True), ("kill", 30)])
        startup.return_value.stop_task.assert_not_called()

    def test_unresponsive_supervisor_is_stopped_via_task_then_killed(self):
        state = {"supervisor": [10]}
        killer = Mock()
        killer.managed_pids.return_value = []
        killer.terminate_pid.side_effect = lambda pid, allow_elevation: (state["supervisor"].clear(), "")[1]
        with patch.object(frp_ui, "frp_supervisor_processes", side_effect=lambda: [{"ProcessId": p} for p in state["supervisor"]]), \
                patch.object(frp_ui, "frp_files_processes", return_value=[]), \
                patch.object(frp_ui, "frp_daemon_processes", return_value=[]), \
                patch.object(frp_ui, "FrpcDaemon", return_value=killer), \
                patch.object(frp_ui.time, "monotonic", side_effect=[0] + [100] * 10), \
                patch.object(frp_ui, "StartupManager") as startup:
            errors = self.controller().shutdown()
        self.assertEqual(errors, [])
        startup.return_value.stop_task.assert_called_once()
        killer.terminate_pid.assert_called_once_with(10, allow_elevation=False)
        self.assertFalse(frp_ui.control_path().exists())

    def ui(self, supervisor, task_info, startup_enabled=True):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.config = {"startup": {"enabled": startup_enabled}}
        ui.log = Mock()
        ui.post_ui = Mock()
        ui.background_text = Mock()
        ui.startup = Mock()
        ui.startup.is_supported.return_value = True
        ui.startup._task_info.return_value = task_info
        ui.startup.task_matches_current_program.side_effect = lambda info: bool(info and info.get("ok"))
        ui.apply_persistent_services = Mock()
        snapshot = {"supervisor": supervisor, "daemon": [2] if supervisor else [], "files": []}
        return ui, patch.object(frp_ui.BackgroundController, "snapshot", return_value=snapshot)

    def test_ui_attaches_to_running_background_without_touching_it(self):
        ui, snap = self.ui([1], {"ok": True})
        with snap:
            ui.attach_background()
        ui.apply_persistent_services.assert_not_called()
        self.assertIn("不重新启动", ui.log.call_args.args[0])

    def test_ui_registers_task_only_when_missing_or_for_another_program(self):
        for info in (None, {"ok": False}):
            ui, snap = self.ui([1], info)
            with snap:
                ui.attach_background()
            ui.apply_persistent_services.assert_called_once()

    def test_ui_starts_background_when_none_is_running(self):
        ui, snap = self.ui([], None)
        with snap:
            ui.attach_background()
        ui.apply_persistent_services.assert_called_once()

    def test_task_match_uses_current_supervisor_command(self):
        manager = frp_ui.StartupManager({})
        command = frp_ui.application_command("--supervisor")
        info = {"execute": command[0], "arguments": subprocess.list2cmdline(command[1:])}
        self.assertTrue(manager.task_matches_current_program(info))
        self.assertFalse(manager.task_matches_current_program({**info, "execute": r"C:\old\WFH.exe"}))
        self.assertFalse(manager.task_matches_current_program(None))

    def test_restart_relaunches_ui_after_this_process_exits(self):
        with patch.object(frp_ui.subprocess, "Popen") as popen, patch.object(frp_ui.threading, "Thread"):
            frp_ui.spawn_ui_after_exit()
        command = popen.call_args.args[0]
        self.assertEqual(command[-2:], ["--after-pid", str(os.getpid())])
        self.assertEqual(popen.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")


class TokenRotationCommandTests(unittest.TestCase):
    TOKEN = "Abc_def-1234567890XYZabcdefghijklmnopqrstu"

    def test_script_edits_config_and_restarts_service_with_quoted_inputs(self):
        script = frp_ui.frps_token_script(self.TOKEN, "/etc/frp/my frps.toml", "frps")
        self.assertIn("f='/etc/frp/my frps.toml'", script)
        self.assertIn(f'auth.token = \\"{self.TOKEN}\\"', script.replace('"', '\\"'))
        self.assertIn("sudo systemctl restart frps", script)
        self.assertIn('sudo cp -p "$f" "$f.bak.$stamp"', script)
        self.assertTrue(script.rstrip().endswith("< /dev/tty"))

    def test_script_rejects_tokens_that_could_break_the_shell(self):
        for token in ("short", "has space and more chars", "quote\"injection-xxxxxxxx", "a|b-cccccccccccccccc"):
            with self.assertRaises(ValueError):
                frp_ui.frps_token_script(token)

    def test_terminal_command_runs_interactive_ssh_with_key_and_port(self):
        remote = {"ssh_host": "relay.test", "ssh_user": "ops", "ssh_port": 2222, "ssh_key": "C:/keys/id"}
        with patch.object(frp_ui, "ssh_client_path", return_value="ssh.exe"), \
                patch.object(frp_ui.shutil, "which", return_value="wt.exe"):
            command, flags = frp_ui.server_terminal_command(remote, "echo x | base64 -d | bash", "T")
        self.assertEqual(command, ["wt.exe", "new-tab", "--title", "T", "ssh.exe", "-t", "-p", "2222",
                                   "-i", "C:/keys/id", "ops@relay.test", "echo x | base64 -d | bash"])
        self.assertEqual(flags, 0)
        with patch.object(frp_ui, "ssh_client_path", return_value="ssh.exe"), \
                patch.object(frp_ui.shutil, "which", return_value=None):
            command, _ = frp_ui.server_terminal_command({"ssh_host": "relay.test", "ssh_user": "ops"}, "cmd", "T")
        self.assertEqual(command[:3], ["cmd.exe", "/k", "ssh.exe"])
        with self.assertRaises(ValueError):
            frp_ui.server_terminal_command({"ssh_host": "relay.test;calc", "ssh_user": "ops"}, "cmd", "T")

    def test_login_problem_reports_only_failures_newer_than_last_success(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "frpc.log"
            log.write_text("10:00 login to server success\n10:05 connect to server error: token in login doesn't match token from configuration\n",
                           encoding="utf-8")
            self.assertIn("Token 与服务器不一致", frp_ui.frpc_login_problem(log))
            with log.open("a", encoding="utf-8") as stream:
                stream.write("10:06 login to server success, get run id\n")
            self.assertEqual(frp_ui.frpc_login_problem(log), "")
            self.assertEqual(frp_ui.frpc_login_problem(Path(temp) / "missing.log"), "")

    def test_apply_new_token_saves_config_and_applied_snapshot_then_restarts(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.log, ui.config, ui.local_action_lock = Mock(), {}, threading.Lock()
        ui.token_text, ui.daemon = Mock(), Mock()
        ui.post_ui, ui.refresh_async = (lambda callback: None), Mock()
        saved, applied = [], {"local_client": {"token": "old"}}
        with patch.object(frp_ui, "load_config", return_value={"local_client": {"token": "old"}, "setup_pending": True}), \
                patch.object(frp_ui, "save_config", side_effect=lambda c: saved.append(json.loads(json.dumps(c)))), \
                patch.object(frp_ui, "patch_applied_config", side_effect=lambda update: update(applied)), \
                patch.object(frp_ui.threading, "Thread", side_effect=lambda target, daemon: Mock(start=target)):
            ui.apply_new_token(self.TOKEN)
            with self.assertRaises(ValueError):
                ui.apply_new_token("bad token")
        self.assertEqual(saved[0]["local_client"]["token"], self.TOKEN)
        self.assertEqual(applied["local_client"]["token"], self.TOKEN)
        self.assertEqual(ui.config["local_client"]["token"], self.TOKEN)
        ui.daemon.restart_tunnel_daemon.assert_called_once_with()

    def test_open_token_terminal_sends_the_script_base64_encoded(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.log = Mock()
        remote = {"ssh_host": "relay.test", "ssh_user": "ops", "frps_config_path": "/etc/frp/frps.toml", "service_name": "frps"}
        with patch.object(frp_ui, "ssh_client_path", return_value="ssh.exe"), \
                patch.object(frp_ui.shutil, "which", return_value="wt.exe"), \
                patch.object(frp_ui.subprocess, "Popen") as popen:
            ui.open_token_terminal(remote, self.TOKEN)
        remote_command = popen.call_args.args[0][-1]
        self.assertTrue(remote_command.startswith("echo ") and remote_command.endswith(" | base64 -d | bash"))
        encoded = remote_command.split()[1]
        self.assertEqual(frp_ui.base64.b64decode(encoded).decode("utf-8"),
                         frp_ui.frps_token_script(self.TOKEN, "/etc/frp/frps.toml", "frps"))
        self.assertNotIn(self.TOKEN, " ".join(popen.call_args.args[0]))


class ServiceConnectTests(unittest.TestCase):
    def setUp(self):
        # Never launch real windows or modal dialogs from these tests.
        for target, name in ((frp_ui.subprocess, "Popen"), (frp_ui.messagebox, "askyesno"),
                             (frp_ui.messagebox, "showerror"), (frp_ui.messagebox, "showinfo")):
            patcher = patch.object(target, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def ui(self, item):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.config = {"remote_server": {"public_ip": "203.0.113.5"}}
        ui.configuration_ready = Mock(return_value=True)
        ui.client_list = Mock()
        ui.client_list.selected.return_value = item
        ui.log = Mock()
        ui.post_ui = lambda callback: callback()
        ui.daemon = Mock()
        return ui

    def run_threads_inline(self):
        return patch.object(frp_ui.threading, "Thread",
                            side_effect=lambda target, args, daemon: Mock(start=lambda: target(*args)))

    def test_rdp_opens_remote_desktop(self):
        ui = self.ui({"name": "Terre-RDP", "service": "RDP", "status": "online", "remote_port": 63380})
        ui.open_selected_service()
        self.Popen.assert_called_once_with(["mstsc", "/v:203.0.113.5:63380"])

    def test_ssh_opens_terminal_directly_without_dialogs(self):
        item = {"name": "Terre-SSH", "service": "SSH", "status": "online", "remote_port": 6001,
                "is_local": True, "local_port": 22}
        ui = self.ui(item)
        with patch.object(frp_ui, "local_port_listening", return_value=True), \
                patch.object(frp_ui, "ssh_reachable", return_value=True), \
                patch.object(frp_ui, "resolve_ssh_user", return_value="shawn"), \
                patch.object(frp_ui, "ssh_terminal_command", return_value=(["wt", "ssh"], 0)) as build, \
                self.run_threads_inline():
            ui.open_selected_service()
        build.assert_called_once_with("203.0.113.5", 6001, "shawn", "SSH Terre-SSH")
        self.Popen.assert_called_once_with(["wt", "ssh"], creationflags=0)
        self.askyesno.assert_not_called()

    def test_ssh_with_dead_far_end_explains_instead_of_opening_terminal(self):
        item = {"name": "jupitor-wsl-ssh", "hostname": "Jupitor", "service": "SSH", "status": "unreachable",
                "remote_port": 6000}
        ui = self.ui(item)
        with patch.object(frp_ui, "ssh_reachable", return_value=False) as probe, self.run_threads_inline():
            ui.open_selected_service()
        probe.assert_called_once_with("203.0.113.5", 6000, fresh=True)
        self.Popen.assert_not_called()
        self.assertIn("Jupitor", self.showerror.call_args.args[1])

    def test_offline_service_is_tried_without_confirmation(self):
        ui = self.ui({"name": "Terre-RDP", "service": "RDP", "status": "offline", "remote_port": 63380})
        ui.open_selected_service()
        self.Popen.assert_called_once()
        self.askyesno.assert_not_called()

    def test_ssh_without_port_uses_saved_allocation(self):
        item = {"name": "Terre-SSH", "service": "SSH", "status": "online", "remote_port": None, "is_local": True}
        ui = self.ui(item)
        ui.saved_extra_port = Mock(return_value=6001)
        self.assertEqual(ui.service_endpoint(item, "SSH"), ("203.0.113.5", 6001))

    def test_ssh_user_resolution_order(self):
        frp_ui.WSL_USERS.clear()
        self.addCleanup(frp_ui.WSL_USERS.clear)
        config = {"ssh_users": {"Other-SSH": "carol"}, "startup": {"wsl_distribution": "Ubuntu"},
                  "extra_proxies": [{"name": "auto", "service": "SSH"}]}
        with patch.dict(os.environ, {"USERNAME": "winuser"}), \
                patch.object(frp_ui.os, "name", "nt"), \
                patch.object(frp_ui, "local_ssh_banner", return_value="SSH-2.0-OpenSSH_9.6p1 Ubuntu"), \
                patch.object(frp_ui, "run_command", return_value=(0, "linuxuser\n", "")) as run:
            self.assertEqual(frp_ui.resolve_ssh_user(config, {"name": "Other-SSH"}), "carol")
            self.assertEqual(frp_ui.resolve_ssh_user(config, {"name": "Terre-SSH", "is_local": True}), "linuxuser")
            self.assertEqual(frp_ui.resolve_ssh_user(config, {"name": "Terre-SSH", "is_local": True}), "linuxuser")
            self.assertEqual(run.call_count, 1)
            self.assertEqual(frp_ui.resolve_ssh_user(config, {"name": "Remote-SSH"}), "winuser")
        with patch.dict(os.environ, {"USERNAME": "winuser"}), \
                patch.object(frp_ui, "local_ssh_banner", return_value="SSH-2.0-OpenSSH_for_Windows_9.5"):
            self.assertEqual(frp_ui.resolve_ssh_user({}, {"name": "Terre-SSH", "is_local": True}), "winuser")

    def test_terminal_command_rejects_unsafe_user_and_uses_cmd_fallback(self):
        with self.assertRaises(RuntimeError):
            frp_ui.ssh_terminal_command("h", 22, "a;calc", "t")
        with patch.object(frp_ui.shutil, "which", return_value=None), \
                patch.object(frp_ui, "ssh_client_path", return_value="ssh.exe"):
            command, flags = frp_ui.ssh_terminal_command("h", 2222, "bob", "t")
        self.assertEqual(command, ["cmd.exe", "/k", "ssh.exe", "-p", "2222", "bob@h"])
        if os.name == "nt":
            self.assertEqual(flags, subprocess.CREATE_NEW_CONSOLE)


class ServiceIconClickTests(unittest.TestCase):
    def test_repeated_activation_opens_once(self):
        from service_icons import ServiceIcons
        icons = ServiceIcons.__new__(ServiceIcons)
        icons.items = [{"name": "a", "service": "RDP", "status": "online"}]
        icons.selected_key = "a"
        icons.last_activation = (None, 0.0)
        icons.activate = Mock()
        icons.activate_selected()
        icons.activate_selected()
        icons.activate.assert_called_once()


class SshProbeTests(unittest.TestCase):
    def serve(self, payload):
        import socket as socket_module
        server = socket_module.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        def accept():
            connection, _ = server.accept()
            with connection:
                if payload:
                    connection.sendall(payload)
                    connection.settimeout(1)
                    try:
                        connection.recv(64)
                    except OSError:
                        pass
        threading.Thread(target=accept, daemon=True).start()
        return server.getsockname()[1]

    def test_banner_is_read_from_a_real_sshd_like_server(self):
        from rdp_probe import ssh_banner
        port = self.serve(b"SSH-2.0-OpenSSH_9.6p1 Ubuntu\r\n")
        self.assertEqual(ssh_banner("127.0.0.1", port), "SSH-2.0-OpenSSH_9.6p1 Ubuntu")

    def test_tunnel_that_closes_immediately_has_no_banner(self):
        from rdp_probe import ssh_banner
        self.assertEqual(ssh_banner("127.0.0.1", self.serve(b"")), "")
        self.assertEqual(ssh_banner("127.0.0.1", self.serve(b"HTTP/1.1 400\r\n")), "")

    def test_probe_results_are_cached(self):
        frp_ui.SSH_PROBES.clear()
        self.addCleanup(frp_ui.SSH_PROBES.clear)
        with patch.object(frp_ui, "ssh_banner", return_value="SSH-2.0-x") as banner:
            self.assertTrue(frp_ui.ssh_reachable("h", 22))
            self.assertTrue(frp_ui.ssh_reachable("h", 22))
            self.assertTrue(frp_ui.ssh_reachable("h", 22, fresh=True))
        self.assertEqual(banner.call_count, 2)


class RemoteShareOpenTests(unittest.TestCase):
    def setUp(self):
        for target, name in ((frp_ui.messagebox, "askyesno"), (frp_ui.messagebox, "showerror"),
                             (frp_ui.os, "startfile"), (frp_ui, "spawn_background")):
            patcher = patch.object(target, name, create=True)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.saved = []
        self.config = {"local_client": {"token": "t"}, "files": {"auto_start": False, "shares": [], "mounts": []}}

    def ui(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.config = {}
        ui.root = Mock()
        ui.log = Mock()
        ui.post_ui = lambda callback: callback()
        ui.local_action_lock = threading.Lock()
        return ui

    def inline(self):
        return patch.object(frp_ui.threading, "Thread",
                            side_effect=lambda target, args, daemon: Mock(start=lambda: target(*args)))

    def test_double_click_mounts_with_derived_entry_and_opens_drive(self):
        mounted = {"Z:\\": False}
        def save(config):
            self.saved.append(json.loads(json.dumps(config)))
            mounted["Z:\\"] = True  # the background applies the new mount
        with patch.object(frp_ui, "winfsp_installed", return_value=True), \
                patch.object(frp_ui, "load_config", side_effect=lambda: json.loads(json.dumps(self.config))), \
                patch.object(frp_ui, "save_config", side_effect=save), \
                patch.object(frp_ui, "validate_files"), \
                patch.object(frp_ui, "frp_supervisor_processes", return_value=[{"ProcessId": 1}]), \
                patch("file_sharing.os.path.exists", return_value=False), \
                patch.object(frp_ui.os.path, "exists", side_effect=lambda path: mounted.get(path, False)), \
                patch.object(frp_ui.time, "sleep"), self.inline():
            self.ui().open_remote_share({"name": "wfh-files-jupitor-share", "label": "jupitor-share", "service": "FILE"})
        mount = self.saved[0]["files"]["mounts"][0]
        self.assertEqual((mount["share_name"], mount["drive"], mount["credentials"]), ("jupitor-share", "Z:", "derived"))
        self.assertTrue(self.saved[0]["files"]["auto_start"])
        self.startfile.assert_called_once_with("Z:\\")
        self.askyesno.assert_not_called()

    def test_already_mounted_share_just_opens(self):
        self.config["files"].update(auto_start=True, mounts=[{"name": "j-remote", "share_name": "jupitor-share", "drive": "Y:"}])
        with patch.object(frp_ui, "winfsp_installed", return_value=True), \
                patch.object(frp_ui, "load_config", side_effect=lambda: json.loads(json.dumps(self.config))), \
                patch.object(frp_ui, "save_config") as save, \
                patch.object(frp_ui.os.path, "exists", return_value=True), self.inline():
            self.ui().open_remote_share({"name": "wfh-files-jupitor-share", "label": "jupitor-share", "service": "FILE"})
        save.assert_not_called()
        self.startfile.assert_called_once_with("Y:\\")

    def test_missing_winfsp_asks_once_and_declining_changes_nothing(self):
        self.askyesno.return_value = False
        with patch.object(frp_ui, "winfsp_installed", return_value=False), \
                patch.object(frp_ui, "save_config") as save, self.inline():
            self.ui().open_remote_share({"name": "wfh-files-x", "label": "x", "service": "FILE"})
        self.askyesno.assert_called_once()
        save.assert_not_called()
