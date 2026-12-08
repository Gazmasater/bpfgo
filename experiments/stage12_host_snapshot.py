"""Read-only snapshot of transient setup delays or host pressure; no process restart."""
import datetime,json,subprocess,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
CONFIG=str(ROOT.parent/'kind-go-lab/.kube/config-linux');NODE='go-lab-control-plane'
def command(args):
    try:
        r=subprocess.run(args,capture_output=True,text=True,timeout=20)
        return dict(returncode=r.returncode,stdout=r.stdout,stderr=r.stderr)
    except Exception as e:return dict(error=repr(e))
jobs={'pods':['kubectl','--kubeconfig',CONFIG,'-n','bpfgo-stage12','get','pods','-o','json'],
      'events':['kubectl','--kubeconfig',CONFIG,'-n','bpfgo-stage12','get','events','-o','json'],
      'docker_stats':['docker','stats','--no-stream','--format','{{json .}}'],
      'node_memory':['docker','exec',NODE,'cat','/proc/meminfo'],
      'node_cpu_psi':['docker','exec',NODE,'cat','/proc/pressure/cpu'],
      'node_memory_psi':['docker','exec',NODE,'cat','/proc/pressure/memory'],
      'node_io_psi':['docker','exec',NODE,'cat','/proc/pressure/io'],
      'node_vmstat':['docker','exec',NODE,'cat','/proc/vmstat'],
      'node_disk':['docker','exec',NODE,'df','-h'],
      'node_boot_id':['docker','exec',NODE,'cat','/proc/sys/kernel/random/boot_id']}
with ThreadPoolExecutor(max_workers=3) as pool:out=dict(zip(jobs,pool.map(command,jobs.values())))
out['wsl']={p:Path('/proc/'+p).read_text() for p in ('meminfo','vmstat','pressure/cpu','pressure/memory','pressure/io','sys/kernel/random/boot_id')}
try:
    pods=json.loads(out['pods']['stdout'])['items'];uids={p['metadata']['uid'] for p in pods}
    out['events_current_pod_uids']=[e for e in json.loads(out['events']['stdout'])['items'] if e.get('involvedObject',{}).get('uid') in uids]
    del out['events']
except Exception as e:out['filter_error']=repr(e)
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S');folder=BASE/'host-snapshots';folder.mkdir(exist_ok=True)
path=folder/(stamp+'.json');path.write_text(json.dumps(out,indent=2)+'\n')
print(path);print(json.dumps({k:out[k] for k in ('node_cpu_psi','node_memory_psi','node_io_psi')}))
if 'pods' in locals():print(json.dumps(dict(pods=len(pods),ready=sum(all(c.get('ready') for c in p['status'].get('containerStatuses',[])) and bool(p['status'].get('containerStatuses')) for p in pods),warnings=[e.get('message') for e in out.get('events_current_pod_uids',[]) if e.get('type')=='Warning'][-5:])))
