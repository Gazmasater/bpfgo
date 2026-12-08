"""Read-only evidence after an automatic control-plane restart was observed."""
import datetime,json,subprocess,time
from concurrent.futures import ThreadPoolExecutor
from stage12_summarize import ROOT,BASE

kube=['kubectl','--kubeconfig',str(ROOT.parent/'kind-go-lab/.kube/config-linux')]
jobs=dict(pods=kube+['get','pods','-A','-o','json'],
    events=kube+['-n','kube-system','get','events','-o','json'],
    previous_etcd=kube+['-n','kube-system','logs','etcd-go-lab-control-plane','--previous','--timestamps=true','--tail=2000'],
    node_identity=['docker','inspect','--format','{{.Id}} {{.State.StartedAt}} {{.RestartCount}}','go-lab-control-plane'])
for component in ('kube-apiserver','kube-controller-manager','kube-scheduler'):
    jobs['previous_'+component]=kube+['-n','kube-system','logs',component+'-go-lab-control-plane','--previous','--timestamps=true','--tail=500']
def collect(args):
    started=time.monotonic()
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=25)
        return dict(args=args,returncode=value.returncode,stdout=value.stdout,stderr=value.stderr,seconds=time.monotonic()-started)
    except Exception as error:return dict(args=args,error=repr(error),seconds=time.monotonic()-started)
with ThreadPoolExecutor(max_workers=4) as executor:results=dict(zip(jobs,executor.map(collect,jobs.values())))
stamp=datetime.datetime.now(datetime.timezone.utc)
path=BASE/'host-snapshots'/('controlplane-'+stamp.strftime('%Y%m%d-%H%M%S')+'.json')
assert not path.exists()
path.write_text(json.dumps(dict(utc=stamp.isoformat(),purpose='Observe automatic restart and event evidence; no restart, resource change, RBAC change or clock modification is performed.',results=results),indent=2)+'\n')
print(path)
if results['pods'].get('returncode')==0:
    initial=json.loads(json.loads((BASE/'inventory.json').read_text())['pods']['stdout'])['items']
    old={(p['metadata']['namespace'],p['metadata']['name'],c['name']):c['restartCount'] for p in initial for c in p['status'].get('containerStatuses',[])}
    for pod in json.loads(results['pods']['stdout'])['items']:
        for c in pod['status'].get('containerStatuses',[]):
            key=(pod['metadata']['namespace'],pod['metadata']['name'],c['name'])
            if key in old and c['restartCount']!=old[key]:print(json.dumps(dict(namespace=key[0],pod=key[1],container=key[2],before=old[key],after=c['restartCount'],state=c['state'],last_state=c.get('lastState'))))
if results['events'].get('returncode')==0:
    for event in json.loads(results['events']['stdout'])['items']:
        if event.get('involvedObject',{}).get('name')=='etcd-go-lab-control-plane' and event.get('reason') in ('Killing','Unhealthy'):
            print(json.dumps({key:event.get(key) for key in ('reason','message','firstTimestamp','lastTimestamp','count')}))
