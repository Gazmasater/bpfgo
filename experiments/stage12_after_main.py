"""Run additional declared baseline-level contrasts only after the main series is clean."""
import json,subprocess,sys,time
from pathlib import Path
from stage12_status import ready,cleanup_complete,unresolved_failure
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
jobs=[]
for plan in ('stage12-hold-plan.json','stage12-scale-plan.json','stage12-history-plan.json'):
    jobs+=json.loads((ROOT/'experiments'/plan).read_text())['jobs']
deadline=time.monotonic()+21600
while True:
    failed=[j['name'] for j in jobs if unresolved_failure(BASE/j['name'])]
    if failed:raise RuntimeError('Main sequence failed; preserve evidence and review: '+str(failed))
    if all(ready(BASE/j['name']) for j in jobs):break
    if time.monotonic()>deadline:raise RuntimeError('Main-sequence wait exceeded six hours')
    time.sleep(10)
assert all(cleanup_complete(BASE/j['name']) for j in jobs)
# The preceding coordinator still performs a brief analysis of history files.
# Wait for that read-only analysis to finish before adding another load.
while not all((BASE/j['name']/'analysis-recovery/summary.json').exists() for j in jobs if j.get('recovery')):
    if time.monotonic()>deadline:raise RuntimeError('History analysis missing')
    time.sleep(5)
time.sleep(5)
subprocess.run([sys.executable,'-u','experiments/stage12_run.py','experiments/stage12-old-levels-plan.json'],cwd=ROOT,check=True)
extra=json.loads((ROOT/'experiments/stage12-old-levels-plan.json').read_text())['jobs']
subprocess.run([sys.executable,'-u','experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in extra]],cwd=ROOT,check=True)
print('OLD_BASELINE_LEVELS_COMPLETE',flush=True)
