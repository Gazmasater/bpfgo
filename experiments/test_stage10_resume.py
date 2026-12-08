"""Protect completed data and frozen settings when recovering interrupted runs."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import stage10_resume as recovery


class RecoveryIntegrity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = self.root/'experiments/results/live-test'
        self.base.mkdir(parents=True)
        self.scope = patch.object(recovery,'ROOT',self.root)
        self.scope.start(); self.addCleanup(self.scope.stop)
        self.write(self.base/'stage10-plan.json',{'calibration_repeats':1})
        for path in ('source/science.py','scoring-source/scorer.py'):
            target = self.base/path; target.parent.mkdir(parents=True,exist_ok=True)
            target.write_text('frozen implementation\n')
            (self.root/target.name).write_bytes(target.read_bytes())
        driver = self.root/'bin/bpfgo-faultload'; driver.parent.mkdir(); driver.write_bytes(b'unchanged stage9')
        self.write(self.base/'provenance.json',dict(
            plan_sha256=recovery.digest(self.base/'stage10-plan.json'),
            source_sha256={'science.py':recovery.digest(self.root/'science.py')},
            driver_sha256=recovery.digest(driver)))
        self.write(self.base/'scoring-freeze.json',dict(t=time.monotonic()-20,
            source_sha256={'scorer.py':recovery.digest(self.root/'scorer.py')}))
        self.write(self.base/'completed.json',['run-000'])
        self.write(self.base/'order.json',[
            ['calibration','control',0,[50,150,300]],['test','tcp',0,[150,50,300]]])
        self.case = self.base/'run-000'; self.case.mkdir()
        self.write(self.case/'assignment.json',dict(split='calibration',scenario='control',repeat=0,amplitudes=[50,150,300]))
        self.write(self.case/'measurements.jsonl',dict(t=time.monotonic()-10))
        self.write(self.case/'manifest.json',{p.name:recovery.digest(p) for p in self.case.iterdir()})

    def write(self,path,value):
        path.write_text(json.dumps(value)+'\n')

    def test_completed_prefix_is_preserved(self):
        before={p.relative_to(self.base):p.read_bytes() for p in self.base.rglob('*') if p.is_file()}
        state=recovery.inspect(self.base)
        self.assertEqual(state['completed'],['run-000'])
        self.assertEqual(len(state['order']),2)
        self.assertEqual(before,{p.relative_to(self.base):p.read_bytes() for p in self.base.rglob('*') if p.is_file()})

    def test_completed_measurement_cannot_be_replaced(self):
        self.write(self.case/'measurements.jsonl',dict(t=1))
        with self.assertRaisesRegex(ValueError,'completed case was changed'):
            recovery.inspect(self.base)

    def test_scientific_source_cannot_change(self):
        (self.root/'science.py').write_text('different algorithm\n')
        with self.assertRaisesRegex(ValueError,'frozen source differs'):
            recovery.inspect(self.base)

    def test_scoring_cannot_change(self):
        (self.root/'scorer.py').write_text('different scoring\n')
        with self.assertRaisesRegex(ValueError,'frozen scoring differs'):
            recovery.inspect(self.base)

    def test_monotonic_epoch_reset_is_rejected(self):
        with patch.object(recovery.time,'monotonic',return_value=0):
            with self.assertRaisesRegex(ValueError,'monotonic epoch changed'):
                recovery.inspect(self.base)

    def test_unexpected_partial_case_is_rejected(self):
        (self.base/'run-002').mkdir()
        with self.assertRaisesRegex(ValueError,'unexpected unfinished cases'):
            recovery.inspect(self.base)


if __name__ == '__main__':
    unittest.main()
