"""Read-only evidence for a slow or unsuccessful workload preparation."""
import concurrent.futures,datetime,json,subprocess,sys,time
from stage12_summarize import ROOT,BASE

case=sys.argv[1];assert (BASE/case/'assignment.json').is_file()
config=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
kube=['kubectl','--kubeconfig',config,'--request-timeout=15s']
commands={'pods':kube+['-n','bpfgo-stage12','get','pods','-o','json'],
    'events':kube+['-n','bpfgo-stage12','get','events','-o','json'],
    'sandboxes':['docker','exec','go-lab-control-plane','crictl','pods','-o','json']}
def get(item):
    key,args=item;start=time.monotonic()
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=20)
        result=dict(returncode=value.returncode,stdout=value.stdout,stderr=value.stderr)
    except Exception as error:result=dict(error=repr(error))
    return key,dict(seconds=time.monotonic()-start,**result)
now=datetime.datetime.now(datetime.timezone.utc)
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:results=dict(pool.map(get,commands.items()))
path=BASE/'host-snapshots'/('preparation-'+now.strftime('%Y%m%d-%H%M%S')+'.json')
assert not path.exists()
path.write_text(json.dumps(dict(utc=now.isoformat(),case=case,read_only=True,results=results),indent=2)+'\n')
print(path,flush=True)
event_result=results['events']
if event_result.get('returncode')==0 and results['pods'].get('returncode')==0:
    current={p['metadata']['uid'] for p in json.loads(results['pods']['stdout']).get('items',[])}
    selected=[e for e in json.loads(event_result['stdout']).get('items',[])
        if e.get('type')=='Warning' and e.get('involvedObject',{}).get('uid') in current]
    print(json.dumps(dict(current_pod_warning_records=len(selected))),flush=True)
    for event in selected[:12]:print(json.dumps({key:event.get(key) for key in ('reason','message','firstTimestamp','lastTimestamp','count')}),flush=True)
