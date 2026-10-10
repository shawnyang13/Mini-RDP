import base64
import json
import os
import unittest
from unittest.mock import Mock, patch

from windows_rdp import ENABLE_SCRIPT, STATUS_SCRIPT, powershell, prepare_rdp, rdp_status


class WindowsRdpTests(unittest.TestCase):
    def setUp(self):
        self.ready = dict(edition='Professional', supported=True, allowed=True,
                          policy_denied=False, port=3389, running=True, listening=True, firewall=True)
        self.emit = Mock()

    def test_ready_machine_is_read_only_even_when_enable_requested(self):
        run = Mock(return_value=(0, json.dumps(self.ready), ''))
        with patch('windows_rdp.os.name', 'nt'):
            self.assertTrue(prepare_rdp(run, 3389, self.emit, enable=True))
        self.assertEqual(run.call_count, 1)

    def test_read_only_check_does_not_enable_disabled_machine(self):
        disabled = dict(self.ready, allowed=False, listening=False, firewall=False)
        run = Mock(return_value=(0, json.dumps(disabled), ''))
        with patch('windows_rdp.os.name', 'nt'):
            self.assertFalse(prepare_rdp(run, 3389, self.emit))
        self.assertEqual(run.call_count, 1)

    def test_first_setup_elevates_and_verifies_listener_afterwards(self):
        disabled = dict(self.ready, allowed=False, listening=False, firewall=False)
        run = Mock(side_effect=[(0, json.dumps(disabled), ''), (0, '', ''),
                                (0, json.dumps(self.ready), '')])
        with patch('windows_rdp.os.name', 'nt'):
            self.assertTrue(prepare_rdp(run, 3389, self.emit, enable=True))
        launcher = base64.b64decode(run.call_args_list[1].args[0][-1]).decode('utf-16-le')
        self.assertIn('-Verb RunAs -WindowStyle Hidden -Wait', launcher)
        self.assertIn(base64.b64encode(ENABLE_SCRIPT.encode('utf-16-le')).decode(), launcher)
        self.assertEqual(run.call_count, 3)

    def test_unsupported_edition_policy_and_custom_port_are_not_overridden(self):
        for changes in (dict(edition='Core', supported=False), dict(policy_denied=True), dict(port=3390)):
            with self.subTest(changes=changes):
                run = Mock(return_value=(0, json.dumps(dict(self.ready, **changes)), ''))
                with patch('windows_rdp.os.name', 'nt'):
                    self.assertFalse(prepare_rdp(run, 3389, self.emit, enable=True))
                self.assertEqual(run.call_count, 1)

    def test_uac_cancellation_is_actionable_and_never_reports_success(self):
        run = Mock(side_effect=[(0, json.dumps(dict(self.ready, allowed=False)), ''), (13, '', 'raw error')])
        with patch('windows_rdp.os.name', 'nt'):
            self.assertFalse(prepare_rdp(run, 3389, self.emit, enable=True))
        self.assertIn('取消', self.emit.call_args.args[0])

    def test_running_service_without_listener_cannot_complete_setup(self):
        status = dict(self.ready, listening=False)
        run = Mock(side_effect=[(0, json.dumps(status), ''), (0, '', ''), (0, json.dumps(status), '')])
        with patch('windows_rdp.os.name', 'nt'):
            self.assertFalse(prepare_rdp(run, 3389, self.emit, enable=True))

    def test_status_read_failure_is_not_misreported_as_disabled_or_ready(self):
        with patch('windows_rdp.os.name', 'nt'):
            for output in ('', '[]', '{}', 'invalid json'):
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, '无法读取'):
                    rdp_status(Mock(return_value=(0, output, '')))

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell parser required')
    def test_powershell_scripts_parse_without_executing_system_changes(self):
        from frp_ui import run_command
        for script in (STATUS_SCRIPT, ENABLE_SCRIPT):
            encoded = base64.b64encode(script.encode('utf-16-le')).decode()
            parser = (
                f"$source=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{encoded}')); "
                "$tokens=$null; $errors=$null; "
                "[System.Management.Automation.Language.Parser]::ParseInput($source,[ref]$tokens,[ref]$errors) | Out-Null; "
                "if ($errors.Count) { $errors | Out-String | Write-Output; exit 1 }; exit 0"
            )
            code, out, err = run_command(powershell(parser), timeout=10)
            self.assertEqual(code, 0, out + err)


if __name__ == '__main__':
    unittest.main()
