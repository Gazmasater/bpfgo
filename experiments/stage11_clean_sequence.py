"""Clean transport-corrected capacity calibration, validation, and full main series."""
import json,subprocess,sys,time,hashlib
from pathlib import Path
from stage11_plan import make
root=Path(__file__).resolve().parents[1]
before=set((root/'experiments/results').glob('live-*'))
capacity=subprocess.Popen([sys.executable,'-u','experiments/stage11.py','--plan','experiments/stage11-clean-capacity-plan.json'],cwd=root)
base=None
while capacity.poll() is None:
    created=set((root/'experiments/results').glob('live-*'))-before
    if len(created)==1:
        candidate=created.pop()
        if (candidate/'completed.json').exists() and (candidate/'stage11-plan.json').exists():base=candidate;break
    time.sleep(.25)
if base is None:raise RuntimeError('capacity runner failed before setup')
method=root/'experiments/stage11_plan.py'
(base/'main-plan-method.py').write_bytes(method.read_bytes())
(base/'main-plan-method-freeze.json').write_text(json.dumps(dict(t=time.monotonic(),sha256=hashlib.sha256(method.read_bytes()).hexdigest()),indent=2)+'\n')
freezer=subprocess.Popen([sys.executable,'-u','experiments/stage11_boundary_v2.py',str(base)],cwd=root)
while freezer.poll() is None:
    if capacity.poll() is not None and capacity.returncode:
        freezer.terminate();freezer.wait();raise RuntimeError('capacity experiment failed')
    time.sleep(1)
if freezer.returncode:raise RuntimeError('capacity freeze failed')
plan=make((base/'capacity-frozen.json').relative_to(root).as_posix())
main_plan=root/'experiments/stage11-clean-main-plan.json'
main_plan.write_text(json.dumps(plan,indent=2)+'\n')
(base/'main-plan-frozen.json').write_bytes(main_plan.read_bytes())
(base/'main-plan-freeze.json').write_text(json.dumps(dict(t=time.monotonic(),sha256=hashlib.sha256(main_plan.read_bytes()).hexdigest()),indent=2)+'\n')
if capacity.wait():raise RuntimeError('capacity validation failed to finish')
for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json'):
    assert json.loads((base/name).read_text())['ok']
refresh=[]
for p in base.glob('capacity-*/transport-container-refresh.jsonl'):
    refresh += [dict(run=p.parent.name,**json.loads(line)) for line in p.read_text().splitlines()]
restarts=sum(json.loads((p/'postgres-after.json').read_text())['status']['containerStatuses'][0]['restartCount'] for p in base.glob('capacity-*') if p.is_dir())
check=dict(ok=not restarts or any(r['query_recovered'] for r in refresh),container_restarts=restarts,refresh_events=refresh)
(base/'transport-restart-validation.json').write_text(json.dumps(check,indent=2)+'\n')
assert check['ok'],'No successful retarget after real container restarts'
print('CLEAN_CAPACITY_COMPLETE '+str(base),flush=True)
subprocess.run([sys.executable,'-u','experiments/stage11.py','--plan',str(main_plan)],cwd=root,check=True)
