"""Read-only process memory mapping; no reading/warming of executable file contents."""
import datetime,json,re,subprocess,time
from stage12_summarize import BASE
from stage12_analyze import read

reference=BASE/'post-maintenance-kubernetes-default-1800/control-plane-start.json'
boundary=read(reference);pods=json.loads(boundary['results']['pods']['stdout'])['items']
pod=next(p for p in pods if p['metadata']['uid']=='01ca9129-e177-4a61-819f-c1368b38b611')
container=next(c for c in pod['status']['containerStatuses'] if c['name']=='kindnet-cni')
identifier=container['containerID'].removeprefix('containerd://')
assert re.fullmatch('[a-f0-9]{64}',identifier)
node=['docker','exec','go-lab-control-plane'];results={};started=time.monotonic()
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')
output=BASE/'host-snapshots'/('kindnet-process-'+stamp+'.json');assert not output.exists()

def command(label,args):
    begin=time.monotonic()
    try:
        value=subprocess.run(node+args,capture_output=True,text=True,timeout=15)
        results[label]=dict(args=args,returncode=value.returncode,stdout=value.stdout,stderr=value.stderr,seconds=time.monotonic()-begin)
        return value.stdout if value.returncode==0 else None
    except Exception as error:
        results[label]=dict(args=args,error=repr(error),seconds=time.monotonic()-begin)
        return None

try:
    raw=command('cri',['crictl','--runtime-endpoint','unix:///run/containerd/containerd.sock','inspect',identifier])
    assert raw,'Container identity read unavailable'
    state=json.loads(raw);assert state['status']['id']==identifier
    pid=int(state['info']['pid']);assert pid>0
    first=command('stat_before',['cat',f'/proc/{pid}/stat'])
    for name in ('status','smaps_rollup','maps','io','cgroup'):
        command(name,['cat',f'/proc/{pid}/{name}'])
    command('executable_link',['readlink',f'/proc/{pid}/exe'])
    last=command('stat_after',['cat',f'/proc/{pid}/stat'])
    same=bool(first and last and first.rsplit(')',1)[1].split()[19]==last.rsplit(')',1)[1].split()[19])
    summary=dict(pid_in_kind_node=pid,container_id=identifier,process_identity_continuous=same)
except Exception as error:
    summary=dict(error=repr(error),container_id=identifier)
finally:
    result=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),boundary_reference=reference.relative_to(BASE).as_posix(),
        elapsed_monotonic_s=time.monotonic()-started,summary=summary,results=results,
        scope='Read-only /proc metadata of the existing kindnet process. No executable file contents, cache drop, limits, signals or workload settings changed. Snapshot collection occurs during the ongoing Kubernetes reference and is recorded as additional observation activity. RSS/smaps belongs to this process, not all file cache charged to the cgroup.')
    output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(dict(path=str(output),elapsed_monotonic_s=result['elapsed_monotonic_s'],**summary)),flush=True)
