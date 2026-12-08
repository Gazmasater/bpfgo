import subprocess
import unittest
from unittest.mock import Mock, patch

from overload_live import saved_load_paths


class RecoveryTests(unittest.TestCase):
    def run_state(self):
        return Mock(remote='/run/bpfgo-faults/live-test')

    @patch('overload_live.subprocess.run')
    def test_reboot_allows_configuration_restore_without_fabricating_logs(self, probe):
        probe.return_value=subprocess.CompletedProcess([],1)
        run=self.run_state()
        run.node.return_value='/sbin/init\n/usr/local/bin/bpfgo-faultload -output /run/other/requests.jsonl\n'
        self.assertEqual(saved_load_paths(run),[])
        run.event.assert_called_once()
        run.node.assert_called_once_with('ps','-eo','args=')

    @patch('overload_live.subprocess.run')
    def test_missing_files_with_live_generator_blocks_restore(self, probe):
        probe.return_value=subprocess.CompletedProcess([],1)
        run=self.run_state()
        run.node.return_value='/usr/local/bin/bpfgo-faultload -output '+run.remote+'/repeat-0/requests-ramp.jsonl'
        with self.assertRaisesRegex(RuntimeError,'still running'):
            saved_load_paths(run)
        run.event.assert_not_called()

    @patch('overload_live.subprocess.run')
    def test_docker_failure_is_not_treated_as_missing_directory(self, probe):
        for code in (1,125):
            with self.subTest(exit_code=code):
                probe.return_value=subprocess.CompletedProcess([],code,stderr=b'cannot connect to Docker')
                run=self.run_state()
                with self.assertRaisesRegex(RuntimeError,'cannot inspect'):
                    saved_load_paths(run)
                run.node.assert_not_called()

    @patch('overload_live.subprocess.run')
    def test_existing_runtime_keeps_nested_process_recovery(self, probe):
        probe.return_value=subprocess.CompletedProcess([],0)
        run=self.run_state()
        path=run.remote+'/repeat-0/requests-ramp.jsonl.pid'
        run.node.return_value=path+'\n'
        self.assertEqual(saved_load_paths(run),[path])


if __name__=='__main__':
    unittest.main()
