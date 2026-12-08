"""Record a serial continuation; stop only two obsolete, idle owned waiters."""
import datetime,hashlib,json,os,random,signal,time
from pathlib import Path
from stage12_status import ready
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
record=BASE/'remaining-work-preparation.json';assert not record.exists()
pending=('scale','history','old-levels','sham','renewal','io-control')
for plan in pending:
    for j in json.loads((ROOT/'experiments'/f'stage12-{plan}-plan.json').read_text())['jobs']:
        assert not (BASE/j['name']).exists(),j['name']
assert all(ready(BASE/j['name']) for j in json.loads((ROOT/'experiments/stage12-hold-plan.json').read_text())['jobs'])
found=[]
for path in Path('/proc').iterdir():
    if not path.name.isdigit():continue
    try:
        argv=(path/'cmdline').read_bytes().decode().split('\0')
        script=next((a for a in argv if Path(a).name in ('stage12_after_old.py','stage12_after_sham.py')),None)
        if not script:continue
        assert 'python' in (path/'exe').resolve().name
        assert (path/'cwd').resolve()==ROOT
        found.append(dict(pid=int(path.name),argv=argv,start_tick=(path/'stat').read_text().rsplit(')',1)[1].split()[19]))
    except (FileNotFoundError,ProcessLookupError):continue
assert len(found)==2,found
value=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),obsolete_waiters=found,
           reason='Both idle waiters precede unstarted conditions. Replace them with one serial coordinator after an audited load-finalization failure. No application or monitor is stopped.',
           state='verified_before_stop')
record.write_text(json.dumps(value,indent=2)+'\n')
for p in found:os.kill(p['pid'],signal.SIGTERM)
time.sleep(2)
assert all(not Path('/proc',str(p['pid'])).exists() for p in found)
value['state']='obsolete_waiters_stopped';record.write_text(json.dumps(value,indent=2)+'\n')
original=ROOT/'experiments/stage12-renewal-plan.json'
renewal=json.loads(original.read_text())['jobs']
references=[dict(name=f'post-maintenance-{env}-default-1800',environment=env,pods=30,pg_cpu=.25,
                 warm='sql_all',rates=[14.5],duration=1800,study='post_maintenance_reference')
            for env in ('docker','kubernetes')]
reason='Automatic Ubuntu upgrades began at 03:09 UTC after all original holds. Add a contemporaneous default-resource reference in each platform before interpreting future lifetime/CPU controls. This does not replace any earlier result.'
created=datetime.datetime.now(datetime.timezone.utc).isoformat()
reference_plan=dict(created_utc=created,purpose=reason,jobs=references)
refpath=ROOT/'experiments/stage12-post-maintenance-plan.json';assert not refpath.exists()
refpath.write_text(json.dumps(reference_plan,indent=2)+'\n')
rng=random.Random(2026120605);environments=['docker','kubernetes'];rng.shuffle(environments);jobs=[]
for env in environments:
    block=[j for j in references+renewal if j['environment']==env];rng.shuffle(block);jobs.extend(block)
extended=dict(created_utc=created,seed=2026120605,purpose=reason,
              design='Two environment blocks, random block order and random order within each pair. One pair per environment; exploratory, not replicated.',
              original_renewal_plan_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),jobs=jobs)
path=ROOT/'experiments/stage12-post-maintenance-paired-plan.json';assert not path.exists()
path.write_text(json.dumps(extended,indent=2)+'\n')
print(json.dumps(dict(stopped=[p['pid'] for p in found],new_references=[j['name'] for j in references],paired_order=[j['name'] for j in jobs])),flush=True)
