import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from instance_session import InstanceBusy, InstanceSession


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

    def test_process_crash_releases_ownership_and_live_process_blocks(self):
        code = ("import sys,time; from instance_session import InstanceSession; "
                "lease=InstanceSession('first','ui',sys.argv[1]); lease.__enter__(); "
                "print('ready',flush=True); time.sleep(60)")
        process = subprocess.Popen([sys.executable, "-c", code, str(self.directory)],
                                   cwd=Path(__file__).parent, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(), "ready")
            with self.assertRaises(InstanceBusy), self.lease("second"):
                pass
        finally:
            process.kill()
            process.wait(timeout=10)
            process.stdout.close()
        with self.lease("second"):
            pass


if __name__ == "__main__":
    unittest.main()
