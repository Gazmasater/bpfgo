"""Convert preserved etcd snapshots to scoped, continuity-checked observations."""
import datetime,json,re
from stage12_analyze import csvsave
from stage12_summarize import BASE

def metrics(text):
    result={}
    for line in text.splitlines():
        if not line or line.startswith('#'):continue
        parts=line.split()
        if len(parts)<2:continue
        try:result[parts[0]]=float(parts[1])
        except ValueError:continue
    return result

def container_identity(pod):
    status=next((c for c in pod.get('status',{}).get('containerStatuses',[]) if c['name']=='etcd'),None)
    if not status or 'running' not in status.get('state',{}):return None
    return (pod['metadata']['uid'],status.get('containerID'),status.get('restartCount'),status['state']['running'].get('startedAt'))

def main():
    snapshots=[];logs=[];seen=set();previous=None
    inventory=json.loads((BASE/'inventory.json').read_text())
    initial_pods=json.loads(inventory['pods']['stdout'])['items']
    initial=next(p for p in initial_pods if p['metadata']['name']=='etcd-go-lab-control-plane')
    original_identity=container_identity(initial)
    for path in sorted((BASE/'host-snapshots').glob('etcd-*.json')):
        value=json.loads(path.read_text());data=value['results'];m=metrics(data.get('metrics',{}).get('stdout',''))
        row=dict(source=path.name,utc=value['utc'],process_start_time_seconds=m.get('process_start_time_seconds'),
                 maintenance_overlap_note='Snapshots from 03:09:12 to 03:28:51 UTC overlap automatic apt maintenance; offline hold analysis began 03:13:38 UTC. Do not treat this whole interval as unloaded relaxation.')
        for task,result in data.items():
            row[task+'_returncode']=result.get('returncode')
            row[task+'_seconds']=result['end_monotonic']-result['start_monotonic']
            row[task+'_error']=result.get('error')
        metric_same=previous is not None and m.get('process_start_time_seconds') is not None and m.get('process_start_time_seconds')==previous[1].get('process_start_time_seconds')
        pod=data.get('pod',{})
        identity=container_identity(json.loads(pod['stdout'])) if pod.get('returncode')==0 else None
        previous_identity=previous[2] if previous else None
        identity_changed=identity is not None and previous_identity is not None and identity!=previous_identity
        external_same=previous is not None and identity is not None and (
            identity==previous_identity or (previous_identity is None and identity==original_identity))
        # etcd is the container's PID1 command. The unchanged pre-run and later
        # container identity brackets both snapshots even when the first API call timed out.
        same=(metric_same or external_same) and not identity_changed
        row['process_start_metric_equal']=metric_same
        row['original_container_identity_preserved']=identity is not None and identity==original_identity
        row['same_container_as_previous_snapshot']=identity==previous_identity if identity is not None and previous_identity is not None else None
        row['known_container_identity_change']=identity_changed
        row['container_identity']=json.dumps(identity)
        row['process_start_metric_delta_s']=m.get('process_start_time_seconds')-previous[1]['process_start_time_seconds'] if previous and m.get('process_start_time_seconds') is not None and previous[1].get('process_start_time_seconds') is not None else None
        row['counter_continuity_verified']=same
        row['interval_start_utc']=previous[0]['utc'] if previous else None
        for stem in ('wal_fsync','backend_commit'):
            prefix='etcd_disk_'+stem+'_duration_seconds'
            count=m.get(prefix+'_count');total=m.get(prefix+'_sum')
            row[stem+'_count']=count;row[stem+'_sum_s']=total
            old_count=previous[1].get(prefix+'_count') if previous else None
            old_total=previous[1].get(prefix+'_sum') if previous else None
            valid=same and None not in (count,total,old_count,old_total) and count>=old_count and total>=old_total
            row[stem+'_count_delta']=count-old_count if valid else None
            row[stem+'_seconds_delta']=total-old_total if valid else None
            row[stem+'_interval_mean_ms']=1000*(total-old_total)/(count-old_count) if valid and count>old_count else None
        for key in ('etcd_server_proposals_failed_total','etcd_server_proposals_pending'):
            row[key]=m.get(key)
        snapshots.append(row)
        if data.get('metrics',{}).get('returncode')==0:previous=(value,m,identity)
        for line in data.get('logs',{}).get('stdout','').splitlines():
            if line in seen:continue
            seen.add(line)
            try:stamp,body=line.split(' ',1);entry=json.loads(body)
            except ValueError:continue
            logs.append(dict(source=path.name,utc=stamp,level=entry.get('level'),message=entry.get('msg'),
                took=entry.get('took'),expected=entry.get('expected-duration'),duration=entry.get('duration'),
                prefix=entry.get('prefix'),start=entry.get('start'),end=entry.get('end')))
    out=BASE/'analysis';out.mkdir(exist_ok=True)
    csvsave(out/'etcd-snapshots.csv',snapshots);csvsave(out/'etcd-log-events.csv',logs)
    (out/'etcd-method.json').write_text(json.dumps(dict(
        method='Counter differences require nondecreasing counters and either identical process_start_time_seconds or unchanged PID1 etcd container identity (Pod UID, container ID, restartCount, running.startedAt). A known container identity change always breaks continuity. For the first timed-out API call, the pre-run original identity and later unchanged identity bracket the metrics. Exported process_start_time_seconds changed by -5s across the original two snapshots with unchanged container identity; this discrepancy is preserved. An automatic restart observed at 05:04:26 UTC creates a new counter epoch, never a negative delta or an apparent improvement. Interval means are delta sum / delta count, not quantiles. Snapshot timings/failures are separate. Logs deduplicated by exact raw line; bounded tails are incomplete.',
        original_container_identity=original_identity,
        source='https://etcd.io/docs/v3.5/metrics/',snapshots=len(snapshots),log_entries=len(logs),
        causal_limit='Slow fsync/commit and IO pressure identify a storage-path symptom; these snapshots do not identify the physical disk, WSL memory reclaim, daemon logging or a Windows process as the unique root cause.'),indent=2)+'\n')
    print(json.dumps(dict(snapshots=len(snapshots),log_entries=len(logs),intervals=[{k:v for k,v in r.items() if k.endswith('mean_ms') or k=='counter_continuity_verified'} for r in snapshots])))

if __name__=='__main__':main()
