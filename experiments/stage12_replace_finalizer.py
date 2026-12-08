"""Stop the idle, owned finalizer before extending the declared measurement plan."""
import datetime,json,os,signal,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
assert not (BASE/'stop-windows-monitor').exists()
assert not (BASE/'io-docker-no-helper-log-1800/assignment.json').exists()
assert not (BASE/'renewal-docker-no-lifetime-1800/complete.json').exists(),'Do not interrupt final data processing'
matches=[]
for path in Path('/proc').iterdir():
    if not path.name.isdigit():continue
    try:
        executable=(path/'exe').resolve().name
        args=(path/'cmdline').read_bytes().split(b'\0')
    except OSError:continue
    if executable.startswith('python') and any(v.endswith(b'/stage12_finalize_data.py') for v in args):matches.append(int(path.name))
assert len(matches)==1,matches
record=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),pid=matches[0],
            reason='Replace idle finalizer so it waits for the newly declared IO control before stopping host observers. No measurement process is interrupted.')
path=BASE/'finalizer-replacement.json';assert not path.exists()
path.write_text(json.dumps(record,indent=2)+'\n')
os.kill(matches[0],signal.SIGTERM)
for _ in range(50):
    if not Path('/proc',str(matches[0])).exists():break
    time.sleep(.1)
assert not Path('/proc',str(matches[0])).exists(),'Old finalizer has not exited'
print(json.dumps(record))
