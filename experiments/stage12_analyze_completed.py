"""Analyze completed confirmation cases while all experiment loads are stopped."""
import json,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
jobs=json.loads((ROOT/'experiments/stage12-confirm-plan.json').read_text())['jobs']
cases=[BASE/j['name'] for j in jobs if (BASE/j['name']/'complete.json').exists() and (BASE/j['name']/'cleanup.json').exists()]
subprocess.run([sys.executable,'-u','experiments/stage12_analyze.py',*map(str,cases)],cwd=ROOT,check=True)
subprocess.run([sys.executable,'-u','experiments/stage12_summarize.py'],cwd=ROOT,check=True)
print('COMPLETED_CONFIRMATION_ANALYZED',len(cases),flush=True)
