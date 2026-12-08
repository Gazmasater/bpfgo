"""Read-only initial Stage 12 inventory and retrospective audit; writes new files only."""
import json,subprocess,datetime,hashlib,statistics,csv,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'experiments/results'/datetime.datetime.now(datetime.timezone.utc).strftime('stage12-%Y%m%d-%H%M%S')
OUT.mkdir()
def save(name,x): (OUT/name).write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n')
def run(args):
    try:
        r=subprocess.run(args,capture_output=True,text=True,timeout=40)
        return dict(args=args,returncode=r.returncode,stdout=r.stdout,stderr=r.stderr)
    except Exception as e:return dict(args=args,error=repr(e))
config=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
inventory={}
commands={
 'uname':['uname','-a'],'memory':['free','-b'],'disk':['df','-h'],
 'processes':['ps','-eo','pid,ppid,comm,pcpu,pmem,args','--sort=-pcpu'],
 'docker':['docker','ps','--no-trunc'],'images':['docker','image','ls','--digests'],
 'postgres_binaries':['sh','-c','command -v psql; ls /usr/lib/postgresql 2>/dev/null'],
 'systemd':['systemctl','is-system-running'],
 'pods':['kubectl','--kubeconfig',config,'get','pods','-A','-o','json'],
 'lab':['kubectl','--kubeconfig',config,'-n','go-lab','get','deployment,statefulset,daemonset,service','-o','json'],
 'node':['docker','inspect','go-lab-control-plane'],
 'pg_image':['docker','image','inspect','postgres:17.7-alpine'],
 'kernel_log':['dmesg','--level=err,warn'],
}
for name,args in commands.items():inventory[name]=run(args)
for path in ('/proc/meminfo','/proc/vmstat','/proc/stat','/proc/pressure/cpu','/proc/pressure/memory','/proc/pressure/io','/proc/swaps','/proc/cmdline','/proc/sys/kernel/hostname','/sys/fs/cgroup/cgroup.controllers','/sys/fs/cgroup/cgroup.subtree_control'):
    try:inventory[path]=Path(path).read_text()
    except Exception as e:inventory[path]=repr(e)
save('inventory.json',inventory)
base=ROOT/'experiments/results/live-20261205-212503'
audit=[]
for job in json.loads((base/'stage11-plan.json').read_text())['jobs']:
    if job['scenario']!='pulse' or job['split']!='test':continue
    case=base/job['name'];anchor=json.loads((case/'clock-anchor-baseline.json').read_text())['origin']
    raw=[json.loads(line) for line in (case/'raw.jsonl').open()]
    frames=[r for r in raw if 12<=r['monotonic']-anchor<=30]
    pairs=[(a,b) for a,b in zip(raw,raw[1:]) if 12<=a['monotonic']-anchor and b['monotonic']-anchor<=30]
    cpus=[];throttles=[];throttledtime=[]
    for a,b in pairs:
        x,y=a['pg_cpu'],b['pg_cpu'];seconds=b['monotonic']-a['monotonic']
        if not x or not y or y['usage_usec']<x['usage_usec']:continue
        cpus.append((y['usage_usec']-x['usage_usec'])/1e6/seconds)
        periods=y.get('nr_periods',0)-x.get('nr_periods',0)
        if periods>0:throttles.append((y['nr_throttled']-x['nr_throttled'])/periods)
        throttledtime.append((y.get('throttled_usec',0)-x.get('throttled_usec',0))/1e6/seconds)
    before=json.loads((case/'postgres-before.json').read_text());after=json.loads((case/'postgres-after.json').read_text())
    values=lambda key:[r['pg'].get(key) for r in frames if r.get('pg') and r['pg'].get(key) is not None]
    med=lambda xs:statistics.median(xs) if xs else None
    statuses=after['status']['containerStatuses']
    audit.append(dict(run=job['name'],fraction=job['fraction'],baseline_samples=len(frames),
        pg_cpu_median=med(cpus),pg_throttled_period_fraction_median=med(throttles),pg_throttled_seconds_per_second_median=med(throttledtime),
        pg_connections_median=med(values('connections')),pg_active_median=med(values('active')),lock_waiters_max=max(values('lock_waiters'),default=None),
        io_waiters_max=max(values('io_waiters'),default=None),restart_delta=statuses[0]['restartCount']-before['status']['containerStatuses'][0]['restartCount'],
        last_termination=statuses[0].get('lastState')))
save('stage11-baseline-audit.json',audit)
with (OUT/'stage11-baseline-audit.csv').open('w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=audit[0]);w.writeheader();w.writerows(audit)
protected={}
for p in (ROOT/'STAGE10_REPORT.md',ROOT/'STAGE11_REPORT.md',base/'analysis/artifact-manifest.json',base/'model-freeze.json',base/'frozen-model.json'):
    protected[p.relative_to(ROOT).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
for p in (ROOT/'experiments').glob('stage11*'):
    if p.is_file():protected[p.relative_to(ROOT).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
save('protected-before.json',protected)
(ROOT/'experiments/stage12-current.txt').write_text(OUT.name+'\n')
print(OUT,flush=True)
print(json.dumps(dict(cases=len(audit),cpu=[x['pg_cpu_median'] for x in audit],throttle=[x['pg_throttled_period_fraction_median'] for x in audit],restarts=sum(x['restart_delta'] for x in audit)),indent=2))
