"""Read-only control-plane evidence during an observed IO-pressure episode."""
import datetime,json,subprocess,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
KUBE=['kubectl','--kubeconfig',str(ROOT.parent/'kind-go-lab/.kube/config-linux'),'-n','kube-system']
jobs=dict(pod=KUBE+['get','pod','etcd-go-lab-control-plane','-o','json'],
          logs=KUBE+['logs','etcd-go-lab-control-plane','--timestamps=true','--since=15m','--tail=2000'],
          metrics=['docker','exec','go-lab-control-plane','curl','--silent','--show-error','--max-time','10','http://127.0.0.1:2381/metrics'])
def run(command):
    start=time.monotonic()
    try:
        value=subprocess.run(command,capture_output=True,text=True,timeout=20)
        return dict(start_monotonic=start,end_monotonic=time.monotonic(),returncode=value.returncode,stdout=value.stdout,stderr=value.stderr)
    except Exception as e:return dict(start_monotonic=start,end_monotonic=time.monotonic(),error=repr(e))
with ThreadPoolExecutor(max_workers=3) as executor:results=dict(zip(jobs,executor.map(run,jobs.values())))
stamp=datetime.datetime.now(datetime.timezone.utc)
path=BASE/'host-snapshots'/('etcd-'+stamp.strftime('%Y%m%d-%H%M%S')+'.json')
path.write_text(json.dumps(dict(utc=stamp.isoformat(),purpose='Read-only after IO stalls observed in etcd cgroup; no configuration/restart/change to etcd or original measurement infrastructure.',results=results),indent=2)+'\n')
print(path)
for name,value in results.items():
    print(json.dumps(dict(name=name,returncode=value.get('returncode'),error=value.get('error'),bytes=len(value.get('stdout','')),seconds=value['end_monotonic']-value['start_monotonic'])))
    if name=='logs':print('\n'.join(value.get('stdout','').splitlines()[-8:]))
    if name=='metrics':
        for line in value.get('stdout','').splitlines():
            if line.startswith(('etcd_disk_wal_fsync_duration_seconds_sum','etcd_disk_wal_fsync_duration_seconds_count',
                                'etcd_disk_backend_commit_duration_seconds_sum','etcd_disk_backend_commit_duration_seconds_count',
                                'etcd_server_proposals_pending ','etcd_server_proposals_failed_total ')):print(line)
