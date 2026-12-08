"""Run the frozen negative control only after the ramp restores successfully."""
import json
from pathlib import Path
import signal
import sys
import time
from overload_live import Ramp,ROOT,save

previous=Path(sys.argv[1]).resolve()
if previous.parent!=(ROOT/'experiments/results').resolve(): raise ValueError('expected local results directory')
# The control plan is copied into the first run before waiting/collection.
plan=json.loads((previous/'negative-control-plan.json').read_text())
deadline=time.monotonic()+2400
while not (previous/'cleanup.json').exists():
    if time.monotonic()>deadline: raise TimeoutError('ramp did not finish in time')
    time.sleep(2)
if not json.loads((previous/'cleanup.json').read_text())['ok']: raise RuntimeError('ramp restoration failed')
if len(json.loads((previous/'completed.json').read_text()))!=6: raise RuntimeError('ramp incomplete')
run=Ramp(plan)
save(previous/'negative-control.json',dict(directory=str(run.base)))
for path in ('experiments/overload_live.py','experiments/overload.py','cmd/faultload/main.go'):
    target=run.base/'source'/path; target.parent.mkdir(parents=True,exist_ok=True)
    target.write_bytes((ROOT/path).read_bytes())
def interrupt(*_): raise KeyboardInterrupt()
signal.signal(signal.SIGTERM,interrupt)
try: run.run()
except BaseException as e: run.event('aborted',error=repr(e)); raise
finally:
    try: run.stop_load()
    finally:
        run.output=run.base; run.remote=run.remote_base; run.cleanup_live()
print('CONTROL_RESULT '+str(run.base),flush=True)
