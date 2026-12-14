import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import file_sharing as files


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class FileConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "app"
        self.folder = Path(self.temp.name) / "共享目录"
        self.folder.mkdir()
        self.share = {"name": "home", "path": str(self.folder), "port": 18780,
                      "username": "personal", "password": 'long"password\\123', "secret_key": "private-key"}
        self.mount = {"name": "home-remote", "share_name": "home", "bind_port": 18781, "drive": "Z:",
                      "username": "personal", "password": self.share["password"], "secret_key": "private-key"}
        self.config = {"local_client": {"server_addr": "127.0.0.1", "server_port": 7000, "token": "test-token"},
                       "files": {"shares": [self.share], "mounts": [self.mount]}}

    def validated(self):
        return files.validate_files(self.config, self.root)

    def test_private_p2p_and_relay_pair_point_to_same_service(self):
        data = tomllib.loads(files.frpc_config(self.config, self.validated(), self.root / "log"))
        self.assertEqual({entry["type"] for entry in data["proxies"]}, {"xtcp", "stcp"})
        self.assertTrue(all(entry["localPort"] == 18780 for entry in data["proxies"]))
        self.assertTrue(all("remotePort" not in entry for entry in data["proxies"]))
        relay, p2p = data["visitors"]
        self.assertEqual(relay["bindPort"], -1)
        self.assertEqual(p2p["fallbackTo"], relay["name"])
        self.assertEqual(p2p["bindAddr"], "127.0.0.1")
        self.assertEqual(p2p["fallbackTimeoutMs"], 1000)
        self.assertTrue(p2p["keepTunnelOpen"])
        self.assertEqual({visitor["serverName"] for visitor in data["visitors"]},
                         {proxy["name"] for proxy in data["proxies"]})
        self.assertTrue(all(entry["transport"]["useEncryption"] for entry in data["visitors"] + data["proxies"]))

    def test_file_only_client_does_not_require_rdp_settings(self):
        self.assertIn('serverPort = 7000', files.frpc_config(self.config, self.validated(), "log"))

    def test_reject_colliding_ports_and_drives(self):
        self.mount["bind_port"] = self.share["port"]
        with self.assertRaisesRegex(ValueError, "duplicate local port"):
            self.validated()
        self.mount["bind_port"] = 18781
        self.config["files"]["mounts"].append(dict(self.mount, name="second", bind_port=18782))
        with self.assertRaisesRegex(ValueError, "unique drive"):
            self.validated()

    def test_reject_remote_paths_missing_credentials_and_control_characters(self):
        for key, value in (("path", "remote:folder"), ("password", ""), ("password", "a\nb"),
                           ("read_only", "false"), ("name", "../outside"), ("port", True)):
            with self.subTest(key=key):
                original = dict(self.share)
                self.share[key] = value
                with self.assertRaises(ValueError):
                    self.validated()
                self.share.clear()
                self.share.update(original)

    def test_reject_sharing_application_credentials(self):
        self.root.mkdir()
        self.share["path"] = str(self.root)
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.validated()

    def test_credentials_are_not_command_line_arguments(self):
        validated = self.validated()
        command, env = files.share_command("rclone", validated["shares"][0], self.root)
        self.assertNotIn(self.share["password"], command)
        self.assertEqual(env["RCLONE_PASS"], self.share["password"])
        command, env = files.mount_command("rclone", validated["mounts"][0], self.root, "obscured", 20000, "rc-secret", "server")
        self.assertNotIn("rc-secret", command)
        self.assertNotIn("obscured", command)
        self.assertEqual(env["RCLONE_CONFIG_WFH_PASS"], "obscured")
        self.assertEqual(command[command.index("--vfs-cache-mode") + 1], "writes")
        self.assertIn("--network-mode", command)

    def test_cache_changes_with_destination_but_not_password(self):
        mount = self.validated()["mounts"][0]
        first, _ = files.mount_command("rclone", mount, self.root, "old", 20000, "rc", "server-a")
        second, _ = files.mount_command("rclone", mount, self.root, "new", 20001, "rc", "server-a")
        third, _ = files.mount_command("rclone", mount, self.root, "new", 20001, "rc", "server-b")
        cache = lambda cmd: cmd[cmd.index("--cache-dir") + 1]
        self.assertEqual(cache(first), cache(second))
        self.assertNotEqual(cache(first), cache(third))

    def test_readonly_enforced_on_server_and_mount(self):
        self.share["read_only"] = self.mount["read_only"] = True
        validated = self.validated()
        self.assertIn("--read-only", files.share_command("rclone", validated["shares"][0], self.root)[0])
        self.assertIn("--read-only", files.mount_command("rclone", validated["mounts"][0], self.root, "pass", 20000, "rc", "server")[0])

    def test_wait_for_queued_uploads_and_errors_not_vfs_reference_count(self):
        self.assertFalse(files.pending_writes({"inUse": 1, "diskCache": {"uploadsQueued": 0}}))
        for stats in ({}, {"diskCache": {"uploadsQueued": 1}},
                      {"diskCache": {"uploadsInProgress": 1}}, {"diskCache": {"erroredFiles": 1}}):
            self.assertTrue(files.pending_writes(stats))

    def test_inherited_rclone_config_and_proxy_are_removed(self):
        with patch.dict(os.environ, {"RCLONE_PASS": "bad", "RCLONE_CONFIG_OTHER_TYPE": "local", "HTTP_PROXY": "bad"}):
            env = files.clean_env()
        self.assertNotIn("RCLONE_PASS", env)
        self.assertNotIn("RCLONE_CONFIG_OTHER_TYPE", env)
        self.assertNotIn("HTTP_PROXY", env)

    @unittest.skipUnless(os.environ.get("WFH_TEST_FRPC"), "set WFH_TEST_FRPC for real FRP verification")
    def test_real_frpc_accepts_generated_configuration(self):
        path = Path(self.temp.name) / "files.toml"
        path.write_text(files.frpc_config(self.config, self.validated(), self.root / "log"), encoding="utf-8")
        result = files.hidden_run([os.environ["WFH_TEST_FRPC"], "verify", "-c", str(path)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class DerivedCredentialTests(unittest.TestCase):
    def setUp(self):
        share = tempfile.TemporaryDirectory()
        app = tempfile.TemporaryDirectory()
        self.addCleanup(share.cleanup)
        self.addCleanup(app.cleanup)
        self.share_dir, self.app_dir = Path(share.name), Path(app.name)

    def config(self, token="frp-token"):
        return {"local_client": {"token": token}, "files": {
            "shares": [{"name": "terre-share", "path": str(self.share_dir), "port": 18780, "credentials": "derived"}],
            "mounts": [{"name": "terre-share-remote", "share_name": "terre-share", "bind_port": 18781,
                        "drive": "Z:", "credentials": "derived"}]}}

    def test_share_and_mount_on_different_machines_agree_without_exchanging_secrets(self):
        validated = files.validate_files(self.config(), self.app_dir)
        share, mount = validated["shares"][0], validated["mounts"][0]
        for key in ("username", "password", "secret_key"):
            self.assertEqual(share[key], mount[key])
        self.assertGreaterEqual(len(share["secret_key"]), 40)

    def test_credentials_depend_on_token_and_share(self):
        base = files.derived_credentials("a", "x")
        self.assertNotEqual(base, files.derived_credentials("b", "x"))
        self.assertNotEqual(base, files.derived_credentials("a", "y"))

    def test_derived_entries_need_the_token(self):
        config = self.config(token="")
        with self.assertRaisesRegex(ValueError, "token"):
            files.validate_files(config, self.app_dir)

    def test_migration_drops_stored_secrets(self):
        config = {"files": {"shares": [{"name": "s", "username": "wfh", "password": "p", "secret_key": "k"}],
                            "mounts": [{"name": "m", "credentials": "manual", "password": "p", "secret_key": "k"}]}}
        self.assertTrue(files.migrate_to_derived_credentials(config))
        self.assertEqual(config["files"]["shares"][0], {"name": "s", "credentials": "derived"})
        self.assertEqual(config["files"]["mounts"][0]["credentials"], "manual")
        self.assertFalse(files.migrate_to_derived_credentials(config))

    def test_auto_mount_picks_free_drive_and_port(self):
        existing = {"shares": [{"name": "terre-share", "port": 18780}],
                    "mounts": [{"name": "a-remote", "share_name": "a", "bind_port": 18781, "drive": "Z:"}]}
        entry = files.auto_mount_entry(existing, "jupitor-share", exists=lambda path: path == "Y:\\")
        self.assertEqual(entry["drive"], "X:")
        self.assertEqual(entry["bind_port"], 18782)
        self.assertEqual(entry["credentials"], "derived")
        self.assertEqual(entry["name"], "jupitor-share-remote")


@unittest.skipUnless(os.environ.get("WFH_TEST_RCLONE"), "set WFH_TEST_RCLONE for loopback WebDAV integration")
class WebDavIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "files"
        self.folder.mkdir()
        self.item = {"name": "test", "path": str(self.folder), "port": free_port(),
                     "username": "wfh", "password": "test-secret", "read_only": False}
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def start_server(self):
        command, env = files.share_command(os.environ["WFH_TEST_RCLONE"], self.item, self.root)
        process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        def cleanup():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        self.addCleanup(cleanup)
        for _ in range(50):
            try:
                self.request("PROPFIND", "", data=b"")
                return
            except OSError:
                if process.poll() is not None:
                    self.fail((self.root / "share-test.log").read_text(encoding="utf-8"))
                time.sleep(0.1)
        self.fail("WebDAV did not start")

    def request(self, method, path, data=None, auth=True):
        request = urllib.request.Request(f'http://127.0.0.1:{self.item["port"]}/{path}', data=data, method=method)
        if auth:
            request.add_header("Authorization", "Basic " + files.base64.b64encode(b"wfh:test-secret").decode())
        request.add_header("Depth", "1")
        with self.opener.open(request, timeout=5) as response:
            return response.status, response.read()

    def test_authenticated_upload_download_mkdir_and_delete(self):
        self.start_server()
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request("GET", "", auth=False)
        self.assertEqual(error.exception.code, 401)
        self.assertEqual(self.request("MKCOL", "folder")[0], 201)
        payload = "中文文件内容".encode() * 1024
        self.assertIn(self.request("PUT", "folder/data.txt", payload)[0], (201, 204))
        self.assertEqual(self.request("GET", "folder/data.txt")[1], payload)
        self.assertEqual((self.folder / "folder/data.txt").read_bytes(), payload)
        self.request("DELETE", "folder/data.txt")
        self.assertFalse((self.folder / "folder/data.txt").exists())

    def test_readonly_server_rejects_upload(self):
        self.item["read_only"] = True
        self.start_server()
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request("PUT", "forbidden.txt", b"data")
        self.assertIn(error.exception.code, (403, 404, 405))
        self.assertFalse((self.folder / "forbidden.txt").exists())

    def test_rclone_mount_credentials_can_read_webdav(self):
        (self.folder / "sample.txt").write_text("sample", encoding="utf-8")
        self.start_server()
        item = {"name": "remote", "share_name": "test", "bind_port": self.item["port"], "drive": "Z:",
                "username": "wfh", "password": "test-secret", "read_only": False}
        executable = os.environ["WFH_TEST_RCLONE"]
        _, env = files.mount_command(executable, item, self.root, files.obscure(executable, "test-secret"),
                                      free_port(), "rc-secret", "test")
        result = files.hidden_run([executable, "lsf", "wfh:", "--config="], env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sample.txt", result.stdout)

    @unittest.skipUnless(os.environ.get("WFH_TEST_FRPS") and os.environ.get("WFH_TEST_FRPC"), "set FRPS and FRPC for relay test")
    def test_xtcp_falls_back_to_stcp_for_upload_and_download(self):
        self.start_server()
        server_port, visitor_port = free_port(), free_port()
        server_path = self.root / "frps.toml"
        server_path.write_text(f'bindAddr = "127.0.0.1"\nbindPort = {server_port}\nauth.method = "token"\nauth.token = "test"\n', encoding="utf-8")
        local = {"server_addr": "127.0.0.1", "server_port": server_port, "token": "test"}
        share = dict(self.item, secret_key="private-key")
        mount = {"name": "remote", "share_name": "test", "bind_port": visitor_port,
                 "secret_key": "private-key", "fallback_timeout_ms": 100}
        provider = files.frpc_config({"local_client": local}, {"shares": [share], "mounts": []}, self.root / "provider.log")
        # Deliberately omit the XTCP provider so the P2P attempt cannot succeed.
        provider = provider[:provider.rfind("[[proxies]]")]
        visitor = files.frpc_config({"local_client": local}, {"shares": [], "mounts": [mount]}, self.root / "visitor.log")
        provider_path, visitor_path = self.root / "provider.toml", self.root / "visitor.toml"
        provider_path.write_text(provider, encoding="utf-8")
        visitor_path.write_text(visitor, encoding="utf-8")
        for executable, path in ((os.environ["WFH_TEST_FRPS"], server_path),
                                 (os.environ["WFH_TEST_FRPC"], provider_path),
                                 (os.environ["WFH_TEST_FRPC"], visitor_path)):
            process = subprocess.Popen([executable, "-c", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            def cleanup(process=process):
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
            self.addCleanup(cleanup)
            time.sleep(0.3)
        self.item["port"] = visitor_port
        deadline = time.monotonic() + 20
        while True:
            try:
                self.request("PUT", "relay.txt", b"relay-upload")
                break
            except OSError:
                if time.monotonic() >= deadline:
                    self.fail((self.root / "visitor.log").read_text(encoding="utf-8"))
                time.sleep(0.2)
        self.assertEqual(self.request("GET", "relay.txt")[1], b"relay-upload")
        self.assertEqual((self.folder / "relay.txt").read_bytes(), b"relay-upload")

    @unittest.skipUnless(os.environ.get("WFH_TEST_FRPC") and os.name == "nt", "Windows daemon test requires FRPC")
    def test_background_share_recovers_after_child_crash_and_stops(self):
        app_root = self.root / "app"
        app_root.mkdir()
        config = {"local_client": {"server_addr": "127.0.0.1", "server_port": free_port(), "token": "test",
                                   "frpc_path": os.environ["WFH_TEST_FRPC"]},
                  "files": {"rclone_path": os.environ["WFH_TEST_RCLONE"],
                            "shares": [dict(self.item, secret_key="private-key")]}}
        private = app_root / "test.json"
        private.write_text(json.dumps(config), encoding="utf-8")
        code = "import json,sys; from pathlib import Path; from file_sharing import FileManager; p=Path(sys.argv[1]); FileManager(json.loads(p.read_text()), p.parent, None).run()"
        command = lambda mode: [sys.executable, "-c", code, str(private), mode]
        with patch.dict(os.environ, {"PYTHONPATH": str(Path(files.__file__).parent)}):
            manager = files.FileManager(config, app_root, command)
            self.assertIn("starting", manager.start())
        self.addCleanup(lambda: manager.stop(force=True) if manager.is_running() else None)
        deadline = time.monotonic() + 15
        while manager.status()["state"] != "running":
            if manager.status()["state"] == "error" or time.monotonic() > deadline:
                self.fail(str(manager.status()))
            time.sleep(0.2)
        self.request("PUT", "daemon.txt", b"daemon-upload")
        self.assertEqual((self.folder / "daemon.txt").read_bytes(), b"daemon-upload")
        child = next(item for item in manager.status()["children"] if item["name"] == "share:test")
        result = files.hidden_run(["taskkill", "/PID", str(child["pid"]), "/F"])
        self.assertEqual(result.returncode, 0)
        deadline = time.monotonic() + 20
        while True:
            current = next(item for item in manager.status()["children"] if item["name"] == "share:test")
            if current["pid"] != child["pid"] and current["running"]:
                break
            if time.monotonic() > deadline:
                self.fail("File daemon did not recover its crashed WebDAV process")
            time.sleep(0.2)
        self.assertEqual(self.request("GET", "daemon.txt")[1], b"daemon-upload")
        manager.stop()
        deadline = time.monotonic() + 15
        while manager.is_running() and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(manager.is_running(), str(manager.status()))
        self.assertEqual(manager.status()["state"], "stopped")


@unittest.skipUnless(os.name == "nt", "Windows process containment")
class ProcessTests(unittest.TestCase):
    def test_job_closure_terminates_only_its_child(self):
        job = files.WindowsJob()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            job.assign(child)
            job.close()
            child.wait(timeout=5)
            self.assertIsNotNone(child.returncode)
        finally:
            job.close()
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)

    def test_instance_lock_is_scoped_to_project(self):
        with tempfile.TemporaryDirectory() as root:
            first = files.InstanceLock(root)
            second = files.InstanceLock(root)
            other = files.InstanceLock(root + "-other")
            try:
                self.assertFalse(first.existing)
                self.assertTrue(second.existing)
                self.assertFalse(other.existing)
            finally:
                other.close()
                second.close()
                first.close()


if __name__ == "__main__":
    unittest.main()
