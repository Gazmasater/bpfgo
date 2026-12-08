"""Short real Docker check of unchanged-driver wrapping and causal clock bounds."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from stage10_analysis import monotonic_origin

ROOT=Path(__file__).resolve().parents[1]
def command(*args): return subprocess.run(list(map(str,args)),capture_output=True,text=True,check=True,timeout=45).stdout

def main():
    pods=json.loads(command('kubectl','--kubeconfig',ROOT.parent/'kind-go-lab/.kube/config','-n','go-lab','get','pods','-l','app=api','-o','json'))['items']
    pod=next(p for p in pods if not p['metadata'].get('deletionTimestamp') and all(c['ready'] for c in p['status']['containerStatuses']))
    with tempfile.TemporaryDirectory(prefix='stage10-clock-') as temporary:
        targets=Path(temporary)/'targets.json'
        targets.write_text(json.dumps([dict(pod=pod['metadata']['name'],pod_uid=pod['metadata']['uid'],url=f"http://{pod['status']['podIP']}:8080/api/items/1")]))
        text=command('docker','run','--rm','--network','container:go-lab-control-plane','-v',str(targets)+':/targets.json:ro',
                     'bpfgo-faultload:stage10-clock','-targets','/targets.json','-output','-','-rps','2','-duration','3s','-start-delay','1s','-drain','1s')
    records=[json.loads(line) for line in text.splitlines()]
    anchor=monotonic_origin(records)
    assert anchor['driver_sha256']==hashlib.sha256((ROOT/'bin/bpfgo-faultload').read_bytes()).hexdigest()
    assert anchor['uncertainty']<.1,anchor
    requests=[json.loads(r['line']) for r in records if r['kind']=='request']
    assert len(requests)>=5 and all(r['status']==200 and not r.get('error') for r in requests),requests
    directory=ROOT/'experiments/results/clock-wrapper-check'; directory.mkdir(exist_ok=True)
    (directory/'wrapped.jsonl').write_text(text)
    (directory/'check.json').write_text(json.dumps(dict(ok=True,anchor=anchor,requests=len(requests)),indent=2))
    print(json.dumps(dict(ok=True,anchor=anchor,requests=len(requests)),indent=2))

if __name__=='__main__': main()
