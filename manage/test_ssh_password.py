import os
import socket
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import paramiko

import frp_ui
from ssh_password import (ConfirmHostKey, HostNotConfirmed, PasswordLogin, PasswordStore,
                          credential_target, endpoint, needs_password_fallback, read_command)


class PasswordLoginTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.read.return_value = None
        self.login = PasswordLogin(self.store)
        self.address = ("example.test", 22, "alice")
        self.target = credential_target(self.address)
        self.endpoint_patch = patch("ssh_password.endpoint", return_value=self.address)
        self.endpoint_patch.start()
        self.addCleanup(self.endpoint_patch.stop)
        self.client_patch = patch("ssh_password.paramiko.SSHClient")
        self.client = self.client_patch.start().return_value
        self.addCleanup(self.client_patch.stop)
        self.command_patch = patch("ssh_password.read_command", return_value=(0, "alice", ""))
        self.command = self.command_patch.start()
        self.addCleanup(self.command_patch.stop)

    def test_prompted_password_saved_only_after_success_and_not_in_command(self):
        self.login.prompt = Mock(return_value=("secret", True))
        self.assertEqual(self.login.run({}, "id -un", 5), (0, "alice", ""))
        self.store.write.assert_called_once_with(self.target, "alice", "secret")
        self.assertFalse(self.client.connect.call_args.kwargs["look_for_keys"])
        self.assertFalse(self.client.connect.call_args.kwargs["allow_agent"])
        self.command.assert_called_once_with(self.client, "id -un", 5)
        self.assertNotIn(self.target, self.login.passwords)
        self.client.close.assert_called_once()

    def test_headless_daemon_uses_saved_password_without_prompt(self):
        self.store.read.return_value = "saved"
        self.assertEqual(self.login.run({}, "true", 5)[0], 0)
        self.assertEqual(self.client.connect.call_args.kwargs["password"], "saved")
        self.store.write.assert_not_called()

    def test_headless_daemon_with_no_password_returns_actionable_error(self):
        code, _, error = self.login.run({}, "true", 5)
        self.assertEqual(code, 255)
        self.assertIn("连接设置", error)
        self.client.connect.assert_not_called()

    def test_forget_does_not_wait_for_a_session_blocked_on_a_prompt(self):
        # A session holds `lock` while the UI password dialog is open; forget runs on the UI thread.
        with self.login.lock:
            done = threading.Event()
            worker = threading.Thread(target=lambda: (self.login.forget({}), done.set()))
            worker.start()
            self.assertTrue(done.wait(2))
        self.store.delete.assert_called()

    def test_cancelled_dialog_is_not_repeated_by_polling(self):
        self.login.prompt = Mock(return_value=None)
        for _ in range(3):
            self.assertEqual(self.login.run({}, "true", 5)[0], 255)
        self.login.prompt.assert_called_once()
        self.login.reset()
        self.login.run({}, "true", 5)
        self.assertEqual(self.login.prompt.call_count, 2)

    def test_wrong_password_is_not_saved_or_retried_forever(self):
        self.login.prompt = Mock(return_value=("wrong", True))
        self.client.connect.side_effect = paramiko.AuthenticationException("bad password")
        for _ in range(3):
            self.assertEqual(self.login.run({}, "true", 5)[0], 255)
        self.login.prompt.assert_called_once()
        self.client.connect.assert_called_once()
        self.store.write.assert_not_called()

    def test_rejected_saved_password_can_be_replaced_by_one_prompt(self):
        self.store.read.return_value = "expired"
        self.login.prompt = Mock(return_value=("new", True))
        self.client.connect.side_effect = [paramiko.AuthenticationException(), None]
        self.assertEqual(self.login.run({}, "true", 5)[0], 0)
        self.store.delete.assert_called_once_with(self.target)
        self.store.write.assert_called_once_with(self.target, "alice", "new")

    def test_session_only_password_reused_by_concurrent_requests(self):
        self.login.prompt = Mock(return_value=("temporary", False))
        threads = [threading.Thread(target=self.login.run, args=({}, "true", 5)) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.login.prompt.assert_called_once()
        self.assertEqual(self.client.connect.call_count, 5)
        self.store.write.assert_not_called()

    def test_changed_host_key_never_runs_command_or_saves_password(self):
        self.login.prompt = Mock(return_value=("secret", True))
        key = paramiko.RSAKey.generate(1024)
        self.client.connect.side_effect = paramiko.BadHostKeyException("example.test", key, key)
        self.assertEqual(self.login.run({}, "true", 5)[0], 255)
        self.command.assert_not_called()
        self.store.write.assert_not_called()

    def test_declined_host_key_does_not_reprompt_during_polling(self):
        self.store.read.return_value = "saved"
        self.client.connect.side_effect = HostNotConfirmed("declined")
        for _ in range(3):
            self.assertEqual(self.login.run({}, "true", 5)[0], 255)
        self.client.connect.assert_called_once()


class SshRoutingTests(unittest.TestCase):
    def test_only_authentication_or_unknown_host_failure_triggers_fallback(self):
        self.assertTrue(needs_password_fallback(255, "alice@host: Permission denied (publickey)."))
        self.assertTrue(needs_password_fallback(255, "Host key verification failed."))
        self.assertFalse(needs_password_fallback(1, "Permission denied (publickey)."))
        self.assertFalse(needs_password_fallback(255, "Connection timed out"))
        self.assertFalse(needs_password_fallback(255, "REMOTE HOST IDENTIFICATION HAS CHANGED! Host key verification failed."))

    def test_native_key_success_and_remote_errors_do_not_prompt(self):
        server = frp_ui.RemoteServer({"remote_server": {"ssh_host": "host"}})
        with patch.object(frp_ui, "run_command", return_value=(1, "", "remote command failed")), \
                patch.object(frp_ui.password_login, "run") as password:
            self.assertEqual(server.ssh("false"), (1, "", "remote command failed"))
        password.assert_not_called()

    def test_native_auth_failure_uses_same_command_and_remote_config(self):
        remote = {"ssh_host": "host", "ssh_user": "alice"}
        server = frp_ui.RemoteServer({"remote_server": remote})
        with patch.object(frp_ui, "run_command", return_value=(255, "", "Permission denied (publickey).")), \
                patch.object(frp_ui.password_login, "run", return_value=(0, "ok", "")) as password:
            self.assertEqual(server.ssh("id", 3), (0, "ok", ""))
        password.assert_called_once_with(remote, "id", 3)

    def test_host_alias_and_explicit_port_are_resolved(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / ".ssh").mkdir()
            (home / ".ssh" / "config").write_text("Host Mars\n HostName 192.0.2.10\n Port 2222\n", encoding="utf-8")
            with patch("ssh_password.Path.home", return_value=home):
                self.assertEqual(endpoint({"ssh_host": "Mars", "ssh_user": "shawn"}), ("192.0.2.10", 2222, "shawn"))
                self.assertEqual(endpoint({"ssh_host": "Mars", "ssh_port": 22})[1], 22)

    def test_credentials_are_isolated_by_host_port_and_user(self):
        addresses = [("a", 22, "u"), ("a", 23, "u"), ("a", 22, "v"), ("b", 22, "u")]
        self.assertEqual(len({credential_target(item) for item in addresses}), 4)


class HostKeyAndChannelTests(unittest.TestCase):
    def test_unknown_host_requires_explicit_confirmation(self):
        key = paramiko.RSAKey.generate(1024)
        client = Mock()
        with tempfile.TemporaryDirectory() as directory:
            policy = ConfirmHostKey(Mock(return_value=False), Path(directory) / "known_hosts")
            with self.assertRaises(paramiko.SSHException):
                policy.missing_host_key(client, "example.test", key)
            client.save_host_keys.assert_not_called()
            policy.prompt.return_value = True
            policy.missing_host_key(client, "example.test", key)
            self.assertTrue(policy.prompt.call_args.args[1][2].startswith("SHA256:"))
            client.save_host_keys.assert_called_once()

    def test_stdout_and_stderr_are_drained_before_exit_status(self):
        client = Mock()
        stdin, stdout, stderr = Mock(), Mock(), Mock()
        client.exec_command.return_value = stdin, stdout, stderr
        channel = stdout.channel
        channel.recv_ready.side_effect = [True, False]
        channel.recv_stderr_ready.side_effect = [True, False]
        channel.recv.return_value = "输出".encode()
        channel.recv_stderr.return_value = b"error"
        channel.exit_status_ready.return_value = True
        channel.recv_exit_status.return_value = 7
        self.assertEqual(read_command(client, "command", 3), (7, "输出", "error"))
        channel.close.assert_called_once()

    def test_command_timeout_closes_channel(self):
        client = Mock()
        stdin, stdout, stderr = Mock(), Mock(), Mock()
        client.exec_command.return_value = stdin, stdout, stderr
        channel = stdout.channel
        channel.recv_ready.return_value = channel.recv_stderr_ready.return_value = False
        channel.exit_status_ready.return_value = False
        self.assertEqual(read_command(client, "command", 0)[0], 124)
        channel.close.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows Credential Manager")
    def test_real_credential_manager_round_trip_with_unicode(self):
        target = "WFH/SSH/test-" + uuid.uuid4().hex
        store = PasswordStore()
        try:
            self.assertIsNone(store.read(target))
            store.write(target, "test-user", "仅用于测试-🔐")
            self.assertEqual(store.read(target), "仅用于测试-🔐")
        finally:
            store.delete(target)
        self.assertIsNone(store.read(target))


class PasswordTransportIntegrationTests(unittest.TestCase):
    def test_real_password_transport_verifies_host_key_and_captures_both_streams(self):
        class Server(paramiko.ServerInterface):
            def check_auth_password(self, username, password):
                return paramiko.AUTH_SUCCESSFUL if (username, password) == ("alice", "test-secret") else paramiko.AUTH_FAILED

            def get_allowed_auths(self, username):
                return "password"

            def check_channel_request(self, kind, channel_id):
                return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

            def check_channel_exec_request(self, channel, command):
                commands.append(command)
                ready.set()
                return True

        commands, failures = [], []
        ready = threading.Event()
        key = paramiko.RSAKey.generate(2048)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(10)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]

        def serve():
            transport = None
            try:
                connection, _ = listener.accept()
                transport = paramiko.Transport(connection)
                transport.add_server_key(key)
                transport.start_server(server=Server())
                channel = transport.accept(10)
                if channel is None or not ready.wait(10):
                    raise AssertionError("SSH exec request was not received")
                channel.sendall(b"x" * 131072)
                channel.sendall_stderr("diagnostic-中文".encode())
                channel.send_exit_status(7)
                channel.shutdown_write()
                channel.close()
                # Keep the transport alive until the client has drained the channel.
                transport.join(5)
            except Exception as exc:
                failures.append(exc)
            finally:
                if transport:
                    transport.close()

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        store = Mock()
        store.read.return_value = "test-secret"
        login = PasswordLogin(store)
        with tempfile.TemporaryDirectory() as directory:
            login.known_hosts = Path(directory) / "known_hosts"
            keys = paramiko.HostKeys()
            keys.add(f"[127.0.0.1]:{port}", key.get_name(), key)
            keys.save(str(login.known_hosts))
            result = login.run({"ssh_host": "127.0.0.1", "ssh_port": port, "ssh_user": "alice"}, "integration-check", 5)
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(commands, [b"integration-check"])
        self.assertEqual(result, (7, "x" * 131072, "diagnostic-中文"))


if __name__ == "__main__":
    unittest.main()
