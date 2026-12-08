"""Explicit continuation after a preserved preparation failure, never an in-place retry."""
import datetime,json,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
def read(p):return json.loads(p.read_text())
def run(args):subprocess.run([sys.executable,'-u',*args],cwd=ROOT,check=True)
original=read(ROOT/'experiments/stage12-confirm-plan.json')['jobs']
failed=BASE/'contrast-1-2'
assert (failed/'failure.json').exists() and read(failed/'cleanup.json')['ok']
assert not (failed/'main-wrapped.jsonl').exists(), 'This continuation is only for the documented preparation-only failure'
assert all(read(BASE/j['name']/'cleanup.json')['ok'] for j in original[:-2])
retry=dict(original[-2],name='contrast-1-2-retry1',retry_of='contrast-1-2',retry_reason='Preparation-only rollout timeout during observed host IO/memory pressure; original failure retained')
jobs=[retry,original[-1]]
plan=ROOT/'experiments/stage12-confirm-continuation-plan.json'
assert not plan.exists(), 'Do not silently reattempt a continuation'
plan.write_text(json.dumps(dict(created_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),jobs=jobs),indent=2)+'\n')
run(['experiments/stage12_run.py',str(plan)])
run(['experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in jobs]])
print('ALL_CONFIRMATION_CONDITIONS_COLLECTED; rebuilding observer V3 BETWEEN series',flush=True)
run(['experiments/stage12_prepare.py'])
for name in ('stage12-hold-plan.json','stage12-scale-plan.json','stage12-history-plan.json'):
    (BASE/'sequence-progress.json').write_text(json.dumps(dict(plan=name,started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat()),indent=2)+'\n')
    run(['experiments/stage12_run.py','experiments/'+name])
    cases=read(ROOT/'experiments'/name)['jobs'];assert all(read(BASE/j['name']/'cleanup.json')['ok'] for j in cases)
    run(['experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in cases]])
print('PLANNED_HOLDS_SCALING_HISTORY_COMPLETE',flush=True)
