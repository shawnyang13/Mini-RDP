import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from instance_session import InstanceBusy, InstanceSession, existing_ui_command


class ExistingUiCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.record = {"pid": 123, "created": 456, "root": str(self.root), "role": "daemon"}

    def test_packaged_background_reopens_without_daemon_flag(self):
        executable = self.root / "Renamed WFH.exe"
        executable.touch()
        process = Mock()
        process.create_time.return_value = 456
        process.exe.return_value = str(executable)
        process.cmdline.return_value = [str(executable), "--daemon"]
        with patch("instance_session.psutil.Process", return_value=process):
            self.assertEqual(existing_ui_command(self.record), [str(executable)])

    def test_source_background_uses_its_own_python_and_script(self):
        script = self.root / "manage" / "frp_ui.py"
        script.parent.mkdir()
        script.touch()
        process = Mock()
        process.create_time.return_value = 456
        process.exe.return_value = sys.executable
        process.cmdline.return_value = [sys.executable, str(script), "--supervisor"]
        with patch("instance_session.psutil.Process", return_value=process):
            self.assertEqual(existing_ui_command(self.record), [str(Path(sys.executable).resolve()), str(script)])

    def test_reused_pid_is_not_launched(self):
        process = Mock()
        process.create_time.return_value = 789
        with patch("instance_session.psutil.Process", return_value=process):
            with self.assertRaisesRegex(RuntimeError, "已退出"):
                existing_ui_command(self.record)
        process.exe.assert_not_called()

    def test_missing_owner_program_is_not_replaced_with_other_copy(self):
        process = Mock()
        process.create_time.return_value = 456
        process.exe.return_value = str(self.root / "missing.exe")
        process.cmdline.return_value = [str(self.root / "missing.exe"), "--daemon"]
        with patch("instance_session.psutil.Process", return_value=process):
            with self.assertRaisesRegex(RuntimeError, "无法找到"):
                existing_ui_command(self.record)


@unittest.skipUnless(os.name == "nt", "Windows runtime ownership")
class InstanceSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name) / "session"

    def lease(self, root="first", role="ui"):
        return InstanceSession(root, role, self.directory)

    def test_duplicate_frontend_and_cross_directory_background_rejected(self):
        with self.lease():
            with self.assertRaises(InstanceBusy), self.lease():
                pass
            with self.assertRaises(InstanceBusy), self.lease("second", "daemon"):
                pass

    def test_frontend_reopens_and_reuses_same_directory_background(self):
        with self.lease(role="daemon"):
            with self.lease():
                pass
            with self.lease():
                pass
            with self.assertRaises(InstanceBusy), self.lease(role="daemon"):
                pass

    def test_new_directory_allowed_after_all_roles_exit(self):
        with self.lease():
            pass
        with self.lease("second"):
            pass

    def test_cross_directory_ui_receives_background_owner(self):
        with self.lease(role="supervisor") as owner:
            with self.assertRaises(InstanceBusy) as raised, self.lease("second"):
                pass
            self.assertEqual(raised.exception.records, [owner.identity])

    def test_process_crash_releases_ownership_and_live_process_blocks(self):
        code = ("import sys,time; from instance_session import InstanceSession; "
                "lease=InstanceSession(sys.argv[2],'ui',sys.argv[1]); lease.__enter__(); "
                "print('ready',flush=True); time.sleep(60)")
        process = subprocess.Popen([sys.executable, "-c", code, str(self.directory), str(Path('first').resolve())],
                                   cwd=Path(__file__).parent, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(), "ready")
            with self.assertRaises(InstanceBusy), self.lease("first"):
                pass
        finally:
            process.kill()
            process.wait(timeout=10)
            process.stdout.close()
        with self.lease("first"):
            pass


if __name__ == "__main__":
    unittest.main()
