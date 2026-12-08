"""Serial remaining measurements, with recorded host readiness after maintenance."""
import datetime,hashlib,json,subprocess,sys,time
from pathlib import Path
from stage12_status import ready
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()

def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def run(script,*args):subprocess.run([sys.executable,'-u','experiments/'+script,*map(str,args)],cwd=ROOT,check=True)
def pressure(kind):
    raw=Path('/proc/pressure',kind).read_text()
    line=next(l for l in raw.splitlines() if l.startswith('some '))
    return float(dict(x.split('=') for x in line.split()[1:])['avg10']),raw
def quiet(label):
    output=BASE/('readiness-'+label+'.jsonl');assert not output.exists()
    started=time.monotonic();quiet_since=None;last_print=0
    with output.open('x',buffering=1) as f:
        while True:
            value=dict(utc=now(),monotonic=time.monotonic(),maintenance={},pressure={})
            for service in ('apt-daily-upgrade.service','apt-daily.service'):
                result=subprocess.run(['systemctl','show',service,'-p','ActiveState','-p','SubState'],capture_output=True,text=True,timeout=10)
                value['maintenance'][service]=dict(returncode=result.returncode,output=result.stdout,stderr=result.stderr)
            for kind in ('cpu','memory','io'):
                avg,raw=pressure(kind);value['pressure'][kind]=dict(avg10=avg,raw=raw)
            inactive=all(s['returncode']==0 and 'ActiveState=inactive\n' in s['output'] for s in value['maintenance'].values())
            clean=inactive and value['pressure']['memory']['avg10']<1 and value['pressure']['io']['avg10']<5
            if not clean:quiet_since=None
            elif quiet_since is None:quiet_since=time.monotonic()
            value['ready_seconds']=time.monotonic()-quiet_since if quiet_since else 0
            value['criteria']='Automatic apt services inactive; host memory PSI some avg10 <1%, IO <5%, continuously for 60 MONOTONIC seconds. Operational gate only, not a validated scientific health boundary.'
            f.write(json.dumps(value)+'\n')
            if time.monotonic()-last_print>=60:
                print(json.dumps(dict(readiness=label,utc=value['utc'],maintenance_inactive=inactive,memory=value['pressure']['memory']['avg10'],io=value['pressure']['io']['avg10'],quiet_seconds=round(value['ready_seconds']))),flush=True);last_print=time.monotonic()
            if value['ready_seconds']>=60:return
            if time.monotonic()-started>7200:raise RuntimeError('Host readiness not obtained within two hours; preserve observations and review')
            time.sleep(5)

def series(plan,label):
    quiet(label)
    jobs=json.loads(plan.read_text())['jobs']
    assert all(not (BASE/j['name']).exists() for j in jobs),'No retries or overwrites without explicit review'
    run('stage12_run.py',plan)
    assert all(ready(BASE/j['name']) for j in jobs)
    run('stage12_analyze.py',*[BASE/j['name'] for j in jobs])

def main():
    record=BASE/'remaining-coordinator.json';assert not record.exists()
    assert json.loads((BASE/'remaining-work-preparation.json').read_text())['state']=='obsolete_waiters_stopped'
    assert not (BASE/'stop-windows-monitor').exists()
    record.write_text(json.dumps(dict(utc=now(),source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        sequence=['scale','history','old-levels','sham','post-maintenance-paired','io-control','offline-finalization'],
        note='Existing plans and failed measurements preserved. Forecast work remains paused.'),indent=2)+'\n')
    quiet('post-maintenance')
    run('stage12_maintenance_snapshot.py')
    commands={'packages':['dpkg-query','-W'],'kernel':['uname','-a'],'time':['timedatectl'],
              'docker':['docker','version'],'python':[sys.executable,'--version']}
    versions=dict(utc=now(),results={})
    for key,args in commands.items():
        r=subprocess.run(args,capture_output=True,text=True,timeout=30)
        versions['results'][key]=dict(returncode=r.returncode,stdout=r.stdout,stderr=r.stderr)
    (BASE/'post-maintenance-platform.json').write_text(json.dumps(versions,indent=2)+'\n')
    for label in ('scale','history','old-levels','sham'):
        series(ROOT/'experiments'/f'stage12-{label}-plan.json',label)
    paired=ROOT/'experiments/stage12-post-maintenance-paired-plan.json'
    for index,job in enumerate(json.loads(paired.read_text())['jobs']):
        plan=BASE/f'paired-long-{index}-plan.json';assert not plan.exists()
        plan.write_text(json.dumps(dict(parent_plan=str(paired),parent_sha256=hashlib.sha256(paired.read_bytes()).hexdigest(),jobs=[job]),indent=2)+'\n')
        series(plan,f'paired-long-{index}')
    quiet('io-control');run('stage12_after_renewal.py')
    run('stage12_finalize_data.py')
    print('REMAINING_DATA_COMPLETE; SCIENTIFIC_REPORT_AND_FIGURES_REQUIRE_REVIEW',flush=True)

if __name__=='__main__':main()
