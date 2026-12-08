"""Final declared counterfactual measurements after the prior serial chain."""
import json,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
jobs=json.loads((ROOT/'experiments/stage12-sham-plan.json').read_text())['jobs'];deadline=time.monotonic()+36000
while True:
    failed=[j['name'] for j in jobs if (BASE/j['name']/'failure.json').exists()]
    if failed:raise RuntimeError('Sham series failed; review first: '+str(failed))
    if all((BASE/j['name']/'analysis/summary.json').exists() and (BASE/j['name']/'cleanup.json').exists() for j in jobs):break
    if time.monotonic()>deadline:raise RuntimeError('Wait exceeded ten hours')
    time.sleep(10)
assert all(json.loads((BASE/j['name']/'cleanup.json').read_text())['ok'] for j in jobs)
time.sleep(5)
subprocess.run([sys.executable,'-u','experiments/stage12_run.py','experiments/stage12-renewal-plan.json'],cwd=ROOT,check=True)
extra=json.loads((ROOT/'experiments/stage12-renewal-plan.json').read_text())['jobs']
subprocess.run([sys.executable,'-u','experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in extra]],cwd=ROOT,check=True)
print('RENEWAL_COUNTERFACTUALS_COMPLETE',flush=True)
