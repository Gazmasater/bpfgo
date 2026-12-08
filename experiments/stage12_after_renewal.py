"""One declared observation-transport control, serially after renewal contrasts."""
import json,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
jobs=json.loads((ROOT/'experiments/stage12-renewal-plan.json').read_text())['jobs']
deadline=time.monotonic()+43200
while True:
    failed=[j['name'] for j in jobs if (BASE/j['name']/'failure.json').exists()]
    if failed:raise RuntimeError('Renewal measurement failed; preserve and review: '+str(failed))
    if all((BASE/j['name']/'cleanup.json').exists() and (BASE/j['name']/'analysis/summary.json').exists() for j in jobs):break
    if time.monotonic()>deadline:raise RuntimeError('Renewal-control wait exceeded twelve hours')
    time.sleep(15)
assert all(json.loads((BASE/j['name']/'cleanup.json').read_text())['ok'] for j in jobs)
assert not (BASE/'stop-windows-monitor').exists(),'Finalizer must include the additional IO control'
time.sleep(10)
# Verify attached stdout with disabled daemon logging before the experiment.
name='s12-222306-io-attach-preflight'
def command(*args):return subprocess.check_output(list(args),text=True,timeout=30)
identifier=command('docker','create','--pull=never','--name',name,'--label','stage12-owner='+BASE.name,
                   '--log-driver','none','--entrypoint','/bin/echo','postgres:17.7-alpine','stage12-attach-verification').strip()
try:
    output=command('docker','start','-a',name)
    state=json.loads(command('docker','inspect',name))[0]
    assert output.strip()=='stage12-attach-verification' and state['State']['ExitCode']==0
    assert state['HostConfig']['LogConfig']['Type']=='none'
    (BASE/'io-attach-preflight.json').write_text(json.dumps(dict(output=output,state=state),indent=2)+'\n')
finally:
    value=json.loads(command('docker','inspect',name))[0]
    assert value['Id']==identifier and value['Config']['Labels']['stage12-owner']==BASE.name
    command('docker','rm',name)
subprocess.run([sys.executable,'-u','experiments/stage12_run.py','experiments/stage12-io-control-plan.json'],cwd=ROOT,check=True)
extra=json.loads((ROOT/'experiments/stage12-io-control-plan.json').read_text())['jobs']
subprocess.run([sys.executable,'-u','experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in extra]],cwd=ROOT,check=True)
print('MEASUREMENT_IO_CONTROL_COMPLETE',flush=True)
