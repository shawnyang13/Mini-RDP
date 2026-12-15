import copy
import gc
import json
import tempfile
import queue
import time
import unittest
from types import SimpleNamespace
from tkinter import Button, Tk, ttk
from pathlib import Path
from unittest.mock import Mock, patch

import frp_ui
from setup_wizard import SetupWizard, connection_checks, form_config, port_range, setup_issues


class SetupTests(unittest.TestCase):
    def setUp(self):
        # Never change the test machine's Windows settings during mocked network diagnostics.
        rdp = patch("setup_wizard.prepare_rdp", return_value=True)
        rdp.start()
        self.addCleanup(rdp.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.frpc = self.root / "frpc.exe"
        self.frpc.touch()
        self.config = json.loads(frp_ui.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
        self.config["files"]["auto_start"] = False
        self.config["local_client"].update(server_addr="server.test", token="not-a-real-secret", frpc_path=str(self.frpc))
        self.config["remote_server"].update(ssh_host="server.test", ssh_user="alice")

    def values(self):
        return dict(server="new.test", server_port="7001", token="new-test-token",
                    ssh_host="", ssh_user="bob", ssh_port="2222", ssh_key="", public_ip="",
                    tunnel=True, ssh_proxy=False, files=False, frpc=str(self.frpc), rclone="missing.exe",
                    share_path=str(self.root / "share"), rdp_range="63380-63390", ssh_range="6000-6010")

    def test_missing_fields_and_executable_are_actionable_without_optional_dependencies(self):
        config = copy.deepcopy(self.config)
        config["local_client"].update(server_addr="YOUR_FRP_SERVER", token="YOUR_TOKEN", frpc_path="missing.exe")
        config["remote_server"]["ssh_user"] = ""
        issues = "\n".join(setup_issues(config, self.root))
        for text in ("服务器地址", "Token", "SSH 登录账号", "frpc.exe"):
            self.assertIn(text, issues)
        self.assertNotIn("rclone", issues)
        self.assertNotIn("WSL", issues)

    def test_ready_config_does_not_require_rclone_or_wsl(self):
        self.assertEqual(setup_issues(self.config, self.root), [])

    def test_file_mount_dependency_checked_only_when_selected(self):
        self.config["files"].update(auto_start=True, mounts=[{"name": "drive"}], rclone_path=str(self.frpc))
        with patch("setup_wizard.winfsp_installed", return_value=False):
            self.assertTrue(any("WinFsp" in item for item in setup_issues(self.config, self.root)))
            self.config["files"]["auto_start"] = False
            self.assertEqual(setup_issues(self.config, self.root), [])

    def test_form_preserves_advanced_fields_and_original_config(self):
        original = copy.deepcopy(self.config)
        self.config["remote_server"]["custom"] = "preserve"
        result = form_config(self.config, self.values())
        self.assertEqual(result["remote_server"]["custom"], "preserve")
        self.assertEqual(result["remote_server"]["ssh_host"], "new.test")
        self.assertEqual(result["local_client"]["server_port"], 7001)
        self.assertFalse(result["extra_proxies"][0]["enabled"])
        self.assertEqual(self.config["local_client"], original["local_client"])

    def test_ports_and_ranges_reject_invalid_input(self):
        for value in ("0", "65536", "not-a-port"):
            values = self.values()
            values["ssh_port"] = value
            with self.assertRaises(ValueError):
                form_config(self.config, values)
        for value in ("9-1", "0-20", "6000", "1-65536"):
            with self.assertRaises(ValueError):
                port_range(value, "test")

    def test_diagnostics_do_not_connect_when_fields_missing(self):
        self.config["local_client"]["token"] = "YOUR_TOKEN"
        remote, run, emit = Mock(), Mock(), Mock()
        with patch("setup_wizard.socket.create_connection") as connect:
            self.assertFalse(connection_checks(self.config, self.root, remote, run, emit))
        remote.assert_not_called()
        run.assert_not_called()
        connect.assert_not_called()

    def test_reachable_port_is_not_reported_as_valid_token(self):
        remote = Mock()
        remote.ssh.return_value = (0, "", "")
        remote.used_ports.return_value = set()
        emit = Mock()
        with patch("setup_wizard.socket.create_connection"):
            self.assertTrue(connection_checks(self.config, self.root, Mock(return_value=remote),
                                              Mock(return_value=(0, "0.71.0", "")), emit))
        output = "\n".join(call.args[0] for call in emit.call_args_list)
        self.assertIn("不代表认证成功", output)
        self.assertNotIn("not-a-real-secret", output)

    def test_ssh_failure_is_actionable_and_does_not_expose_raw_errors(self):
        remote = Mock()
        remote.ssh.return_value = (255, "", "secret detail")
        emit = Mock()
        with patch("setup_wizard.socket.create_connection"):
            self.assertFalse(connection_checks(self.config, self.root, Mock(return_value=remote),
                                               Mock(return_value=(0, "0.71.0", "")), emit))
        output = "\n".join(call.args[0] for call in emit.call_args_list)
        self.assertIn("SSH：登录失败", output)
        self.assertNotIn("secret detail", output)
        remote.used_ports.assert_not_called()

    def test_local_rdp_not_ready_blocks_completion_before_remote_connections(self):
        remote, run = Mock(), Mock()
        with patch('setup_wizard.prepare_rdp', return_value=False) as rdp:
            self.assertFalse(connection_checks(self.config, self.root, remote, run, Mock(), enable_rdp=True))
        self.assertTrue(rdp.call_args.kwargs['enable'])
        remote.assert_not_called()
        run.assert_not_called()

    def test_local_rdp_is_not_required_when_local_tunnel_is_disabled(self):
        self.config['local_client']['enabled'] = False
        remote = Mock()
        remote.ssh.return_value = (0, '', '')
        with patch('setup_wizard.prepare_rdp') as rdp, patch('setup_wizard.socket.create_connection'):
            self.assertTrue(connection_checks(self.config, self.root, Mock(return_value=remote), Mock(), Mock()))
        rdp.assert_not_called()

    def test_pending_supervisor_never_starts_services(self):
        with patch("frp_ui.subprocess.Popen") as start, patch("frp_ui.FileManager") as files:
            frp_ui.ServiceSupervisor().tick({"setup_pending": True})
        start.assert_not_called()
        files.assert_not_called()

    def test_saved_draft_keeps_background_on_last_applied_config(self):
        draft = copy.deepcopy(self.config)
        draft.update(setup_pending=True)
        draft["local_client"]["server_addr"] = "draft.test"
        applied = copy.deepcopy(self.config)
        with patch("frp_ui.load_config", return_value=draft), \
                patch("frp_ui.read_applied_config", return_value=applied):
            self.assertEqual(frp_ui.load_background_config()["local_client"]["server_addr"], "server.test")
        with patch("frp_ui.load_config", return_value=draft), \
                patch("frp_ui.read_applied_config", return_value=None):
            self.assertTrue(frp_ui.load_background_config()["setup_pending"])

    def test_save_config_records_applied_snapshot_only_when_confirmed(self):
        private = self.root / "config" / "frp-ui.config.json"
        with patch("frp_ui.active_config_path", return_value=private):
            draft = copy.deepcopy(self.config)
            draft["setup_pending"] = True
            frp_ui.save_config(draft)
            self.assertFalse(frp_ui.applied_config_path().exists())
            frp_ui.save_config(self.config)
            self.assertEqual(frp_ui.applied_config_path().name, "frp-ui.config.applied.json")
            self.assertEqual(frp_ui.read_applied_config()["local_client"]["server_addr"], "server.test")
            frp_ui.save_config(draft)
            self.assertFalse(frp_ui.read_applied_config().get("setup_pending"))

    def test_incomplete_ui_skips_remote_poll_and_startup_registration(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.config = {"setup_pending": True}
        ui.post_ui = Mock()
        ui.remote = Mock()
        ui.enable_startup = Mock()
        ui.refresh()
        ui.apply_persistent_services()
        ui.remote.status.assert_not_called()
        ui.enable_startup.assert_not_called()

    def test_old_valid_config_does_not_need_completion_marker(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.config = self.config
        self.assertTrue(ui.configuration_ready())
        ui.config["setup_pending"] = True
        self.assertFalse(ui.configuration_ready())

    def test_missing_openssh_client_uses_bundled_password_login(self):
        remote = {"ssh_host": "server.test", "ssh_user": "alice"}
        with patch("frp_ui.shutil.which", return_value=None), \
                patch("frp_ui.password_login.run", return_value=(0, "ok", "")) as password, \
                patch("frp_ui.run_command") as native:
            self.assertEqual(frp_ui.RemoteServer({"remote_server": remote}).ssh("true"), (0, "ok", ""))
        password.assert_called_once_with(remote, "true", 10)
        native.assert_not_called()

    def test_explicitly_selecting_deleted_optional_services_creates_valid_entries(self):
        self.config["extra_proxies"] = []
        self.config["files"]["shares"] = []
        values = self.values()
        values.update(ssh_proxy=True, files=True, rclone=str(self.frpc))
        config = form_config(self.config, values)
        self.assertEqual(config["extra_proxies"][0]["remote_port_range"], [6000, 6010])
        self.assertTrue(config["extra_proxies"][0]["enabled"])
        share = config["files"]["shares"][0]
        self.assertEqual(share["path"], values["share_path"])
        self.assertEqual(share["credentials"], "derived")
        self.assertNotIn("secret_key", share)
        self.assertEqual(setup_issues(config, self.root), [])

    def test_new_unconfigured_installation_defaults_to_optional_services_off(self):
        self.config["local_client"]["token"] = "YOUR_TOKEN"
        self.config["files"]["auto_start"] = True
        with patch("frp_ui.save_config"):
            frp_ui.initialize_service_defaults(self.config)
            self.assertTrue(self.config["setup_pending"])
            self.assertFalse(self.config["files"]["auto_start"])
            self.assertFalse(self.config["extra_proxies"][0]["enabled"])
            self.config["files"]["auto_start"] = True
            frp_ui.initialize_service_defaults(self.config)
            self.assertTrue(self.config["files"]["auto_start"])

    def test_saved_draft_never_restarts_or_launches_existing_daemon(self):
        draft = copy.deepcopy(self.config)
        draft.update(setup_pending=True)
        draft["local_client"]["server_addr"] = "draft.test"
        daemon = frp_ui.FrpcDaemon(self.config, Mock(), run_monitor=False)
        daemon.run_monitor = True
        with patch("frp_ui.load_config", return_value=draft), \
                patch("frp_ui.read_applied_config", return_value=None), \
                patch.object(daemon, "stop_process") as stop, \
                patch("frp_ui.subprocess.Popen") as launch:
            daemon.reload_service_settings()
            self.assertIsNone(daemon._launch())
        stop.assert_not_called()
        launch.assert_not_called()
        self.assertEqual(daemon.config["local_client"]["server_addr"], "server.test")


class WizardWindowTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        SetupTests.setUp(self)
        self.tk = Tk()
        self.tk.withdraw()
        def destroy():
            self.tk.update_idletasks()
            self.tk.destroy()
            self.app.setup_window = None
            gc.collect()
        self.addCleanup(destroy)
        self.callbacks = queue.Queue()
        self.app = SimpleNamespace(root=self.tk, config=self.config, setup_window=None,
                                   post_ui=self.callbacks.put, apply_setup_config=Mock())
        self.saved = []

    def wizard(self):
        panel = SetupWizard(self.app, self.root, self.root / "config/frp-ui.config.json",
                            lambda config: self.saved.append(copy.deepcopy(config)), Mock(), Mock(), Mock())
        self.app.setup_window = panel
        return panel

    def complete(self, panel):
        deadline = time.monotonic() + 3
        while panel.busy and time.monotonic() < deadline:
            try:
                self.callbacks.get(timeout=.02)()
            except queue.Empty:
                pass
        self.assertFalse(panel.busy)

    def test_missing_token_preserves_account_and_draft_choices_after_reopen(self):
        self.config["local_client"]["token"] = "YOUR_TOKEN"
        panel = self.wizard()
        self.assertEqual(panel.values["ssh_user"].get(), "alice")
        self.assertIn("Token", panel.output.get("1.0", "end"))
        panel.values["ssh_user"].set("bob")
        panel.values["files"].set(True)
        panel.draft()
        self.assertTrue(self.saved[-1]["setup_pending"])
        self.app.apply_setup_config.assert_called_once_with(self.saved[-1], connect=False)
        self.app.config = self.saved[-1]
        panel.close()
        reopened = self.wizard()
        self.assertEqual(reopened.values["ssh_user"].get(), "bob")
        self.assertTrue(reopened.values["files"].get())

    def test_invalid_existing_range_still_opens_and_explains_error(self):
        self.config["local_client"]["remote_port_range"] = [9, 1]
        panel = self.wizard()
        self.assertIn("起止端口", panel.output.get("1.0", "end"))

    def test_incomplete_check_does_not_save_or_connect(self):
        self.config["local_client"]["token"] = "YOUR_TOKEN"
        panel = self.wizard()
        panel.check(connect=True)
        self.complete(panel)
        self.assertIn("尚未就绪", panel.output.get("1.0", "end"))
        self.assertEqual(self.saved, [])
        panel.remote_factory.assert_not_called()
        self.app.apply_setup_config.assert_not_called()

    def test_enable_button_prepares_rdp_without_requiring_server_or_saving_config(self):
        self.config['local_client']['token'] = 'YOUR_TOKEN'
        panel = self.wizard()
        with patch('setup_wizard.prepare_rdp', return_value=True) as enable:
            panel.rdp_button.invoke()
            self.complete(panel)
        self.assertTrue(enable.call_args.kwargs['enable'])
        panel.remote_factory.assert_not_called()
        self.assertEqual(self.saved, [])
        self.app.apply_setup_config.assert_not_called()

    def test_ssh_login_uses_unsaved_form_and_does_not_save_or_start_services(self):
        panel = self.wizard()
        panel.values['ssh_host'].set('edited.test')
        panel.values['ssh_user'].set('edited-user')
        panel.remote_factory.return_value.ssh.return_value = (0, '', '')
        with patch('setup_wizard.password_login.reset'):
            panel.ssh_button.invoke()
            self.complete(panel)
        config = panel.remote_factory.call_args.args[0]
        self.assertEqual(config['remote_server']['ssh_host'], 'edited.test')
        self.assertEqual(config['remote_server']['ssh_user'], 'edited-user')
        self.assertEqual(self.saved, [])
        self.app.apply_setup_config.assert_not_called()

    def test_forget_password_uses_current_form_account(self):
        panel = self.wizard()
        panel.values['ssh_host'].set('edited.test')
        panel.values['ssh_user'].set('edited-user')
        with patch('setup_wizard.password_login.forget') as forget:
            panel.forget_button.invoke()
        self.assertEqual(forget.call_args.args[0]['ssh_host'], 'edited.test')
        self.assertEqual(forget.call_args.args[0]['ssh_user'], 'edited-user')

    def test_settings_contains_connection_entry_and_editor_belongs_to_connection(self):
        def buttons(widget):
            result = []
            for child in widget.winfo_children():
                if isinstance(child, Button):
                    result.append(child)
                result.extend(buttons(child))
            return result
        with patch.object(frp_ui.FrpUi, 'update_startup_text_async'), \
                patch.object(frp_ui.FrpUi, 'drain_ui_queue'), \
                patch.object(frp_ui.FrpUi, 'tick'), \
                patch.object(frp_ui.FrpUi, 'schedule_refresh'), \
                patch.object(frp_ui.FrpUi, 'refresh_versions_async'), \
                patch.object(frp_ui.FrpUi, 'apply_persistent_services') as start, \
                patch.object(frp_ui.FrpUi, 'refresh_async'), \
                patch('frp_ui.save_config') as save:
            ui = frp_ui.FrpUi(self.tk, self.config)
            self.addCleanup(setattr, frp_ui.password_login, 'prompt', None)
            self.assertNotIn('连接设置', [button.cget('text') for button in buttons(self.tk)])
            ui.open_settings()
            settings = ui.settings_window
            self.tk.deiconify()
            settings.geometry('580x350')
            self.tk.update()
            labels = [button.cget('text') for button in buttons(settings)]
            self.assertNotIn('SSH login', labels)
            self.assertNotIn('Edit configuration', labels)
            canvas = ui.settings_canvas
            self.assertLess(canvas.yview()[1], 1.0)
            bottom = next(b for b in buttons(settings) if b.cget('text') == 'Disable at sign-in')
            before = canvas.yview()[0]
            bottom.event_generate('<MouseWheel>', delta=-120)
            self.tk.update()
            self.assertGreater(canvas.yview()[0], before)
            canvas.yview_moveto(1)
            self.tk.update_idletasks()
            self.assertLessEqual(bottom.winfo_rooty() + bottom.winfo_height(),
                                 canvas.winfo_rooty() + canvas.winfo_height())
            canvas.yview_moveto(0)
            next(b for b in buttons(settings) if b.cget('text') == '打开连接设置').invoke()
            panel = ui.setup_window
            self.assertIs(panel.window.master, settings)
            panel.values['server'].set('draft.test')
            panel.config_button.invoke()
            self.assertIs(ui.config_editor_window.master, panel.window)
            parsed = json.loads(ui.config_editor_text.get('1.0', 'end'))
            self.assertEqual(parsed['local_client']['server_addr'], 'draft.test')
            parsed['remote_server']['custom'] = 'keep-advanced'
            parsed['remote_server']['ssh_user'] = 'new-user'
            ui.config_editor_text.delete('1.0', 'end')
            ui.config_editor_text.insert('1.0', json.dumps(parsed))
            start.reset_mock()
            ui.save_config_editor()
            self.assertTrue(save.call_args.args[0]['setup_pending'])
            self.assertEqual(panel.values['ssh_user'].get(), 'new-user')
            self.assertEqual(panel.candidate()['remote_server']['custom'], 'keep-advanced')
            start.assert_not_called()
            panel.close()
            self.assertTrue(settings.winfo_exists())
            self.assertIs(settings.grab_current(), settings)
            ui.close_settings()

    def test_header_has_only_about_and_settings_and_about_shows_relay_and_versions(self):
        def widgets(widget, kind):
            result = []
            for child in widget.winfo_children():
                if isinstance(child, kind):
                    result.append(child)
                result.extend(widgets(child, kind))
            return result
        from tkinter import Label
        self.config["remote_server"].update(ssh_host="relay.test", ssh_user="ops", public_ip="203.0.113.5")
        self.config["local_client"]["server_port"] = 7000
        with patch.object(frp_ui.FrpUi, 'update_startup_text_async'), \
                patch.object(frp_ui.FrpUi, 'drain_ui_queue'), \
                patch.object(frp_ui.FrpUi, 'tick'), \
                patch.object(frp_ui.FrpUi, 'schedule_refresh'), \
                patch.object(frp_ui.FrpUi, 'refresh_versions_async') as versions, \
                patch.object(frp_ui.FrpUi, 'apply_persistent_services'), \
                patch.object(frp_ui.FrpUi, 'refresh_async'):
            ui = frp_ui.FrpUi(self.tk, self.config)
            self.addCleanup(setattr, frp_ui.password_login, 'prompt', None)
            main = [button.cget('text') for button in widgets(self.tk, Button)]
            for removed in ('Files', 'Dashboard v2', 'Check updates'):
                self.assertNotIn(removed, main)
            self.assertIn('About', main)
            self.assertIn('Settings', main)
            # Tunnel controls now live on the cards they act on.
            for kept in ('Stop', 'Restart', 'Reconnect', 'Disconnect'):
                self.assertIn(kept, main)

            with patch.object(ui, 'open_files') as open_files:
                ui.open_settings()
                settings = [button.cget('text') for button in widgets(ui.settings_window, Button)]
                self.assertIn('管理共享文件夹', settings)
                self.assertNotIn('Check updates', settings)
                versions.assert_not_called()
                next(b for b in widgets(ui.settings_window, Button) if b.cget('text') == '管理共享文件夹').invoke()
            open_files.assert_called_once_with()
            ui.close_settings()

            ui.open_about()
            about = ui.about_window
            texts = [label.cget('text') for label in widgets(about, Label)]
            self.assertIn('server.test:7000', texts)
            self.assertIn('ops@relay.test', texts)
            self.assertTrue(any(text.startswith('v' + frp_ui.APP_VERSION) for text in texts))
            self.assertFalse(any('not-a-real-secret' in str(text) for text in texts))
            versions.assert_called_once_with()
            ui.open_about()
            self.assertIs(ui.about_window, about)
            ui.close_about()
            self.assertIsNone(ui.about_window)

    def test_rotate_token_applies_on_server_then_switches_this_machine(self):
        self.app.open_token_terminal = Mock()
        self.app.apply_new_token = Mock()
        panel = self.wizard()
        old = panel.values["token"].get()
        panel.generate_button.invoke()
        dialog = panel.token_dialog
        token = dialog.token.get()
        self.assertGreaterEqual(len(token), 40)
        self.assertNotEqual(token, old)
        self.assertEqual(panel.values["token"].get(), old)  # nothing changes until step 2
        dialog.server_button.invoke()
        self.app.open_token_terminal.assert_called_once()
        remote, sent = self.app.open_token_terminal.call_args.args
        self.assertEqual((remote["ssh_host"], remote["ssh_user"], sent), ("server.test", "alice", token))
        self.assertTrue(dialog.regenerate_button.instate(["disabled"]))
        with patch.object(panel, "check") as check:
            dialog.local_button.invoke()
        self.app.apply_new_token.assert_called_once_with(token)  # saved at once, not only after checks pass
        check.assert_called_once_with()
        self.assertEqual(panel.values["token"].get(), token)
        self.assertIsNone(panel.token_dialog)
        self.assertFalse(dialog.window.winfo_exists())
        panel.close()

    def test_rotate_token_cancel_keeps_token_and_step_two_without_step_one_asks(self):
        self.app.open_token_terminal = Mock()
        panel = self.wizard()
        old = panel.values["token"].get()
        panel.rotate_token()
        dialog = panel.token_dialog
        with patch("setup_wizard.messagebox.askyesno", return_value=False) as ask, patch.object(panel, "check") as check:
            dialog.local_button.invoke()
        ask.assert_called_once()
        check.assert_not_called()
        dialog.close()
        self.assertEqual(panel.values["token"].get(), old)
        self.app.open_token_terminal.assert_not_called()
        panel.close()

    def test_successful_check_commits_configuration_and_enables_services(self):
        self.config["files"]["shares"] = []
        panel = self.wizard()
        panel.values["files"].set(True)
        with patch("setup_wizard.connection_checks", return_value=True):
            panel.check(connect=True)
            self.complete(panel)
        self.assertFalse(self.saved[-1]["setup_pending"])
        self.assertIsNone(self.app.setup_window)
        self.app.apply_setup_config.assert_called_once_with(self.saved[-1], connect=True)

    def test_masked_token_and_actions_fit_minimum_window_with_scrollable_pages(self):
        panel = self.wizard()
        panel.window.geometry("700x580")
        panel.window.deiconify()
        self.tk.update()
        for index in range(4):
            panel.tabs.select(index)
            self.tk.update_idletasks()
            for button in (panel.check_button, panel.save_button, panel.connect_button):
                self.assertTrue(button.winfo_ismapped())
                self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                     panel.window.winfo_rootx() + panel.window.winfo_width())
                self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                     panel.window.winfo_rooty() + panel.window.winfo_height())
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        entries = [w for w in descendants(panel.window) if isinstance(w, ttk.Entry)]
        token = next(w for w in entries if str(w.cget("textvariable")) == str(panel.values["token"]))
        self.assertEqual(token.cget("show"), "*")

    def test_dashboard_automatically_opens_setup_without_starting_backend(self):
        self.config["local_client"]["token"] = "YOUR_TOKEN"
        self.config["setup_pending"] = True
        with patch.object(frp_ui.FrpUi, "update_startup_text_async"), \
                patch.object(frp_ui.FrpUi, "drain_ui_queue"), \
                patch.object(frp_ui.FrpUi, "tick"), \
                patch.object(frp_ui.FrpUi, "schedule_refresh"), \
                patch.object(frp_ui.FrpUi, "apply_persistent_services") as start:
            ui = frp_ui.FrpUi(self.tk, self.config)
            self.addCleanup(setattr, frp_ui.password_login, "prompt", None)
            deadline = time.monotonic() + 1
            while ui.setup_window is None and time.monotonic() < deadline:
                self.tk.update()
                time.sleep(.01)
            self.assertIsNotNone(ui.setup_window)
            self.assertIn("尚未完成", ui.setup_status.get())
            start.assert_not_called()
            with patch.object(ui, "open_setup") as open_setup:
                ui.open_files()
                ui.open_rdp()
            self.assertEqual(open_setup.call_count, 2)


if __name__ == "__main__":
    unittest.main()
