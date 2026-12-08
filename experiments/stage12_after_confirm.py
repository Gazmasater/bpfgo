"""Continue authorized real measurements sequentially, with no overlapping loads."""
import json,subprocess,sys,time,datetime
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
def read(p):return json.loads(p.read_text())
def run(args):subprocess.run([sys.executable,'-u',*args],cwd=ROOT,check=True)
jobs=read(ROOT/'experiments/stage12-confirm-plan.json')['jobs'];deadline=time.monotonic()+7200
while True:
    failures=[j['name'] for j in jobs if (BASE/j['name']/'failure.json').exists()]
    if failures:raise RuntimeError('Confirmation stopped; preserve failures and review before continuing: '+str(failures))
    if all((BASE/j['name']/'complete.json').exists() and (BASE/j['name']/'cleanup.json').exists() for j in jobs):break
    if time.monotonic()>deadline:raise RuntimeError('Confirmation wait exceeded two hours')
    time.sleep(5)
assert all(read(BASE/j['name']/'cleanup.json')['ok'] for j in jobs)
print('CONFIRMATION_FINISHED; rebuilding diagnostics v3 BETWEEN series',flush=True)
run(['experiments/stage12_prepare.py'])
run(['experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in jobs]])
for plan in ('stage12-hold-plan.json','stage12-scale-plan.json','stage12-history-plan.json'):
    (BASE/'sequence-progress.json').write_text(json.dumps(dict(plan=plan,started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat()),indent=2)+'\n')
    run(['experiments/stage12_run.py','experiments/'+plan])
    cases=read(ROOT/'experiments'/plan)['jobs']
    assert all(read(BASE/j['name']/'cleanup.json')['ok'] for j in cases)
    run(['experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in cases]])
print('PLANNED_HOLDS_SCALING_HISTORY_COMPLETE',flush=True)
