import unittest
from pathlib import Path
from unittest.mock import patch
from stage11_resume import ResumedExperiment

class ResumeTests(unittest.TestCase):
    def run_call(self,phase,args):
        runner=ResumedExperiment.__new__(ResumedExperiment);runner.api_retry_phase=phase;runner.output=Path('unused')
        failure=RuntimeError('etcdserver: request timed out')
        with patch('stage11_resume.StabilityExperiment.kube',side_effect=[failure,'ok']) as call, \
             patch('stage11_resume.append') as journal,patch('stage11_resume.time.sleep'):
            if phase and args[0]=='get':
                self.assertEqual(runner.kube(*args),'ok');self.assertEqual(call.call_count,2);journal.assert_called_once()
            else:
                with self.assertRaises(RuntimeError):runner.kube(*args)
                self.assertEqual(call.call_count,1);journal.assert_not_called()
    def test_measurement_not_retried(self):self.run_call(None,('get','pod','postgres-0'))
    def test_final_metadata_read_retried(self):self.run_call('finish_case',('get','pod','postgres-0'))
    def test_mutation_not_retried(self):self.run_call('configure',('create','-f','-'))

if __name__=='__main__':unittest.main()
