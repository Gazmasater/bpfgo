"""Read-only evidence for a failed preparation; no experimental measurements."""
import json,sys,subprocess,datetime
from pathlib import Path
from overload_live import ROOT,command,save
base=Path(sys.argv[1]);out=base/('setup-failure-diagnostics-'+datetime.datetime.now(datetime.timezone.utc).strftime('%H%M%S'));out.mkdir()
config=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
for name,args in [
    ('postgres-events',('-n','go-lab','get','events','--field-selector','involvedObject.name=postgres-0')),
    ('statefulset-events',('-n','go-lab','get','events','--field-selector','involvedObject.name=postgres')),
    ('statefulset',('-n','go-lab','get','statefulset','postgres')),
    ('postgres',('-n','go-lab','get','pod','postgres-0')),
    ('node',('get','node','go-lab-control-plane'))]:
    try:save(out/(name+'.json'),json.loads(command('kubectl','--kubeconfig',config,*args,'-o','json')))
    except Exception as e:save(out/(name+'-error.json'),dict(error=repr(e)))
try:
    logs=command('kubectl','--kubeconfig',config,'-n','kube-system','logs','kube-controller-manager-go-lab-control-plane','--since=20m','--tail=300')
    (out/'controller.log').write_text(logs)
except Exception as e:save(out/'controller-error.json',dict(error=repr(e)))
print(out)
try:
    state=json.loads(command('docker','exec','go-lab-control-plane','crictl','ps','-a','-o','json'))
    save(out/'node-containers.json',state)
    for role in ('etcd','kube-controller-manager','kube-scheduler'):
        containers=sorted((c for c in state['containers'] if c['metadata']['name']==role),key=lambda c:c['createdAt'],reverse=True)
        for i,c in enumerate(containers[:2]):
            try:
                result=subprocess.run(['docker','exec','go-lab-control-plane','crictl','logs','--tail=150',c['id']],capture_output=True,text=True,timeout=30)
                (out/(role+'-'+str(i)+'.log')).write_text(result.stdout+result.stderr)
            except Exception as e:save(out/(role+'-'+str(i)+'-error.json'),dict(error=repr(e)))
except Exception as e:save(out/'node-diagnostics-error.json',dict(error=repr(e)))
