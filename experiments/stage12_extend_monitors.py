"""Continue bounded watchers in new files near expiry; no experiment is started here."""
import datetime,json,os,subprocess,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
assert os.name=='nt','Run this supervisor from Windows'
env=dict(os.environ);env['WSL_UTF8']='1'
env['PATH']=';'.join(p for p in env['PATH'].split(';') if not p.lower().startswith(('\\\\wsl.localhost\\ubuntu\\','\\\\wsl$\\ubuntu\\')))
pwsh=['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File']
schedule=[
    ('2026-12-06T04:29:30+00:00','host',pwsh+[str(ROOT/'experiments/stage12_windows.ps1'),'-OutputDirectory',str(BASE),'-Segment','-continuation','-Hours','10']),
    ('2026-12-06T04:55:00+00:00','clocks',['wsl.exe','-d','Ubuntu-24.04','-u','root','--cd','/mnt/c/Users/admin/bpfgo-procnet','--','python3','-u','experiments/stage12_clocks.py','--segment=-continuation','--hours','10']),
    ('2026-12-06T05:58:30+00:00','pressure',pwsh+[str(ROOT/'experiments/stage12_windows_pressure.ps1'),'-OutputDirectory',str(BASE),'-Segment','-continuation','-Hours','10'])]
children=[];files=[];record=[]
for timestamp,label,command in schedule:
    due=datetime.datetime.fromisoformat(timestamp)
    while datetime.datetime.now(datetime.timezone.utc)<due:
        if (BASE/'stop-windows-monitor').exists():break
        time.sleep(10)
    if (BASE/'stop-windows-monitor').exists():break
    output=(BASE/('monitor-continuation-'+label+'.log')).open('xb');files.append(output)
    child=subprocess.Popen(command,cwd=ROOT,env=env,stdout=output,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
    children.append((label,child));record.append(dict(label=label,pid=child.pid,started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat()))
    (BASE/'monitor-continuation.json').write_text(json.dumps(record,indent=2)+'\n');print(json.dumps(record[-1]),flush=True)
for label,child in children:
    result=child.wait();print(json.dumps(dict(label=label,returncode=result)),flush=True)
for f in files:f.close()
