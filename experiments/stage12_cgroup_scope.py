"""Read-only cgroup scope audit; it never changes limits, cache, swap, or processes."""
import argparse,datetime,hashlib,json,os,subprocess,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
FILES=('memory.pressure','io.pressure','cpu.pressure','memory.events','memory.events.local','memory.current','memory.max','memory.high','memory.swap.current','memory.stat','io.stat','cpu.stat','cpu.max','cgroup.procs')
def psi(text):
    for line in text.splitlines():
        if line.startswith('some '):return float(dict(v.split('=') for v in line.split()[1:])['avg10'])
    return None
def sample():
    start=time.monotonic();cpu=time.process_time();groups={};errors=[]
    for directory,children,_ in os.walk('/sys/fs/cgroup'):
        if len(groups)>=10000 or time.monotonic()-start>10:errors.append('bounded scan exceeded');break
        values={}
        for name in FILES:
            try:values[name]=Path(directory,name).read_text()
            except OSError as e:values[name]='ERROR: '+str(e)
        values['children_count']=len(children);groups[directory.removeprefix('/sys/fs/cgroup') or '/']=values
    return dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),monotonic_start=start,
        collection_seconds=time.monotonic()-start,collector_cpu_seconds=time.process_time()-cpu,cgroups=groups,errors=errors)
def brief(value):
    a=[dict(path=k,memory_psi=psi(v['memory.pressure']),memory_current=v['memory.current'].strip(),
            memory_max=v['memory.max'].strip(),events_local=v['memory.events.local'].strip()) for k,v in value['cgroups'].items()]
    a=sorted(a,key=lambda v:v['memory_psi'] or 0,reverse=True)
    print(json.dumps(dict(groups=len(a),collection_seconds=value['collection_seconds'],collector_cpu_seconds=value['collector_cpu_seconds'],top=a[:5])),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('--once',action='store_true');p.add_argument('--hours',type=float,default=6)
    p.add_argument('--segment',default='');args=p.parse_args()
    assert not args.segment or args.segment.replace('-','').isalnum()
    suffix=('-'+args.segment) if args.segment else ''
    first=sample();brief(first)
    if args.once:
        path=BASE/'host-snapshots'/('cgroups-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')+'.json')
        path.write_text(json.dumps(first)+'\n');print(path);return
    output=BASE/('cgroup-scope'+suffix+'.jsonl');assert not output.exists(),'Do not overwrite or duplicate a scope collector'
    source=Path(__file__).read_bytes();(BASE/('source-cgroup-scope'+suffix+'.py')).write_bytes(source)
    meta=dict(started_utc=first['utc'],period_seconds=15,source_sha256=hashlib.sha256(source).hexdigest(),
        scope='All visible cgroups, hierarchy retained. Do not sum parent and child counters. Original segment started during hold-linux-1800; later segments continue after original collector exit. Each segment has its own archived source.',
        mutation='None: read only; no clock, cache, swap, cgroup limit, process or application setting changed.')
    for name,command in [('docker_names',['docker','ps','--no-trunc','--format','{{json .}}']),
                         ('pod_names',['kubectl','--kubeconfig',str(ROOT.parent/'kind-go-lab/.kube/config-linux'),'get','pods','-A','-o','custom-columns=UID:.metadata.uid,NS:.metadata.namespace,NAME:.metadata.name'])]:
        try:
            r=subprocess.run(command,capture_output=True,text=True,timeout=20);meta[name]=dict(returncode=r.returncode,stdout=r.stdout,stderr=r.stderr)
        except Exception as e:meta[name]=dict(error=repr(e))
    (BASE/('cgroup-scope'+suffix+'-metadata.json')).write_text(json.dumps(meta,indent=2)+'\n')
    start=time.monotonic()
    with output.open('x',buffering=1) as f:
        f.write(json.dumps(first)+'\n')
        while time.monotonic()-start<args.hours*3600 and not (BASE/'stop-windows-monitor').exists():
            time.sleep(15)
            if (BASE/'stop-windows-monitor').exists():break
            f.write(json.dumps(sample())+'\n')
if __name__=='__main__':main()
