"""Continue read-only collection only after the original owned collector exits."""
import datetime,json,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
found=[]
for path in Path('/proc').iterdir():
    if not path.name.isdigit():continue
    try:
        argv=(path/'cmdline').read_bytes().decode().split('\0')
        if any(Path(a).name=='stage12_cgroup_scope.py' for a in argv) and '--once' not in argv:
            assert (path/'cwd').resolve()==ROOT and 'python' in (path/'exe').resolve().name
            found.append(dict(pid=int(path.name),argv=argv,start_tick=(path/'stat').read_text().rsplit(')',1)[1].split()[19]))
    except (FileNotFoundError,ProcessLookupError):continue
assert len(found)==1,found
original=found[0];record=BASE/'scope-continuation-supervisor.json';assert not record.exists()
record.write_text(json.dumps(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),original=original,
    action='No interruption. Start a new named segment only after this PID/starttick exits; shared stop flag cancels continuation.'),indent=2)+'\n')
while not (BASE/'stop-windows-monitor').exists():
    try:alive=Path('/proc',str(original['pid']),'stat').read_text().rsplit(')',1)[1].split()[19]==original['start_tick']
    except FileNotFoundError:alive=False
    if not alive:
        subprocess.run([sys.executable,'-u','experiments/stage12_cgroup_scope.py','--segment','continuation','--hours','10'],cwd=ROOT,check=True)
        break
    time.sleep(15)
print('SCOPE_CONTINUATION_SUPERVISOR_FINISHED',flush=True)
