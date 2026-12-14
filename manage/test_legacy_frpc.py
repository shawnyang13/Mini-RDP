import base64
import unittest
from unittest.mock import Mock, patch
from legacy_frpc import migration_script, retire_legacy_frpc


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self):
        self.config = {'local_client': {'server_addr': 'server.test', 'local_port': 3389}}

    @patch('legacy_frpc.os.name', 'nt')
    def test_no_legacy_config_does_not_elevate(self):
        run = Mock(return_value=(0, '', ''))
        self.assertTrue(retire_legacy_frpc(self.config, run, Mock()))
        self.assertEqual(run.call_count, 1)

    @patch('legacy_frpc.os.name', 'nt')
    def test_match_or_access_denial_elevates_and_failure_blocks_takeover(self):
        for result in (2, 3):
            run = Mock(side_effect=[(result, '', ''), (13, '', '')])
            self.assertFalse(retire_legacy_frpc(self.config, run, Mock()))
            script = base64.b64decode(run.call_args.args[0][-1]).decode('utf-16-le')
            self.assertIn('-Verb RunAs', script)

    @patch('legacy_frpc.os.name', 'nt')
    def test_read_errors_do_not_stop_processes(self):
        run = Mock(return_value=(1, '', ''))
        self.assertFalse(retire_legacy_frpc(self.config, run, Mock()))
        self.assertEqual(run.call_count, 1)

    def test_current_installer_name_is_recognized(self):
        script = migration_script(self.config)
        self.assertIn("[Environment]::MachineName + '-RDP'", script)
        self.assertIn('win-[ab]-rdp', script)

    @patch('legacy_frpc.os.name', 'nt')
    def test_elevated_not_legacy_is_not_reported_as_retired(self):
        emit = Mock()
        run = Mock(side_effect=[(3, '', ''), (4, '', '')])
        self.assertTrue(retire_legacy_frpc(self.config, run, emit))
        self.assertNotIn('已停用', ' '.join(str(c.args[0]) for c in emit.call_args_list))

    def test_server_text_is_literal_and_port_validated(self):
        self.config['local_client']['server_addr'] = "server'; exit 9; '"
        self.assertIn("$expectedServer='server''; exit 9; '''", migration_script(self.config))
        self.config['local_client']['local_port'] = 0
        with self.assertRaises(ValueError):
            migration_script(self.config)


if __name__ == '__main__':
    unittest.main()
