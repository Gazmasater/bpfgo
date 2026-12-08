"""Preserve logs of the owned failed PG Pod through Docker, without API access."""
import datetime,json,subprocess,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
case=BASE/'hold-kubernetes-1800';pod=json.loads((case/'postgres-before.json').read_text())
assert pod['metadata']['namespace']=='bpfgo-stage12' and pod['metadata']['labels']['stage12-owner']==BASE.name
uid=pod['metadata']['uid'];stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')
folder=BASE/'host-snapshots'/('failed-kubernetes-pg-logs-'+stamp);folder.mkdir()
source='go-lab-control-plane:/var/log/pods/bpfgo-stage12_postgres_'+uid+'/postgres/.'
start=time.monotonic()
try:
    result=subprocess.run(['docker','cp',source,str(folder)],capture_output=True,text=True,timeout=30)
    value=dict(returncode=result.returncode,stdout=result.stdout,stderr=result.stderr)
except Exception as e:value=dict(error=repr(e))
value.update(source=source,pod_uid=uid,seconds=time.monotonic()-start)
(folder/'capture.json').write_text(json.dumps(value,indent=2)+'\n');print(folder);print(json.dumps(value))
