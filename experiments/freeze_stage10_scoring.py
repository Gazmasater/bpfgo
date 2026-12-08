"""Seal a scoring correction before any held-out run begins."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import time

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(); parser.add_argument('directory',type=Path); args=parser.parse_args(); base=args.directory.resolve()
completed=json.loads((base/'completed.json').read_text())
assert not (base/'frozen-model.json').exists(),'held-out phase already started'
assert all(json.loads((base/n/'assignment.json').read_text())['split']=='calibration' for n in completed)
assert all(json.loads((p/'assignment.json').read_text())['split']=='calibration' for p in base.glob('run-*'))
paths=['experiments/stage10_scoring.py','experiments/stage10_report.py','experiments/test_stage10.py','docs/stage10-scoring-amendment.md']
hashes={}
for path in paths:
    target=base/'scoring-source'/path; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes((ROOT/path).read_bytes()); hashes[path]=hashlib.sha256(target.read_bytes()).hexdigest()
record=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),t=time.monotonic(),calibration_completed=completed,source_sha256=hashes,
            reason='Calibration exposed long invalid scrapes. Censor incomplete forecast horizons and use causal emission timestamps with bounded monotonic anchor; no change to classifier, predictor, interventions or split.')
(base/'scoring-freeze.json').write_text(json.dumps(record,indent=2)+'\n')
print(json.dumps(record,indent=2))
