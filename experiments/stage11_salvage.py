"""Capture an exited-successfully driver whose Pod later became DeadlineExceeded.

Run only while the original experiment still waits for final metadata. It does not
change Pod status, mark completion, or alter any existing measurement record.
"""
import json,subprocess,sys,time
from pathlib import Path
from overload_live import ROOT,NODE,command,save
from stage10 import digest

base=Path(sys.argv[1]).resolve();path=base/sys.argv[2]
config=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
def kube(*args):return json.loads(command('kubectl','--kubeconfig',config,'-n','go-lab',*args,'-o','json'))
job=json.loads((path/'assignment.json').read_text());manifest=json.loads((path/'driver-pod-manifest.json').read_text())
pod=kube('get','pod',manifest['metadata']['name']);status=pod['status']
assert status['phase']=='Failed' and status['reason']=='DeadlineExceeded'
states=status['containerStatuses'];assert len(states)==1 and states[0]['state']['terminated']['exitCode']==0
remote='/run/bpfgo-faults/'+base.name+'/'+path.name+'/archive/wrapped.jsonl'
assert any(v.get('hostPath',{}).get('path')==str(Path(remote).parent) for v in pod['spec']['volumes'])
with (path/'wrapped-requests.jsonl').open('xb') as f:
    subprocess.run(['docker','exec',NODE,'cat',remote],stdout=f,stderr=subprocess.PIPE,check=True,timeout=60)
assert digest(path/'wrapped-requests.jsonl')==command('docker','exec',NODE,'sha256sum',remote).split()[0]
count=0;last=0.
with (path/'requests.jsonl').open('x') as out:
    for line in (path/'wrapped-requests.jsonl').open():
        value=json.loads(line)
        if value['kind']=='request':
            row=json.loads(value['line']);count+=1;last=max(last,row['elapsed_seconds']);out.write(value['line']+'\n')
assert count and last>=job['duration_seconds']-1
save(path/'driver-pod-state.json',pod)
save(path/'pods-after.json',kube('get','pods','-l','app=api'))
save(path/'postgres-after.json',kube('get','pod','postgres-0'))
save(path/'monitor-after.json',kube('get','pods','-l','app=bpfgo'))
start=time.monotonic()
cp=json.loads(command('kubectl','--kubeconfig',config,'-n','kube-system','get','pods','-o','json'))
save(path/'control-plane-after.json',dict(started=start,completed=time.monotonic(),pods=cp))
save(path/'completion-exception.json',dict(t=time.monotonic(),reason='container exit 0 with complete valid archive; Pod subsequently DeadlineExceeded',
    request_records=count,last_http_elapsed=last,driver_state_preserved=True,node_archive_sha256=digest(path/'wrapped-requests.jsonl'),
    case_not_rerun=True,metadata_collected_before_cleanup=True))
print(json.dumps(dict(captured=True,request_records=count,last_http_elapsed=last)),flush=True)
