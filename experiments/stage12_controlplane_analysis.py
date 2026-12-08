"""Separate unchanged configuration from observed automatic runtime restarts."""
import json
from stage12_analyze import read,csvsave
from stage12_summarize import BASE


def main():
    initial=json.loads(read(BASE/'inventory.json')['pods']['stdout'])['items']
    before={(p['metadata']['namespace'],p['metadata']['name'],c['name']):(p,c)
        for p in initial if p['metadata']['namespace'] in ('kube-system','go-lab')
        for c in p['status'].get('containerStatuses',[])}
    observations=[];events=[];logs=[];seen=set()
    sources=list((BASE/'host-snapshots').glob('controlplane-*.json'))+list(BASE.glob('*/control-plane-*.json'))
    for path in sorted(sources):
        value=read(path);results=value['results'];uids={p['metadata']['uid'] for p,c in before.values()}
        source=path.relative_to(BASE).as_posix()
        if results.get('pods',{}).get('returncode')==0:
            for pod in json.loads(results['pods']['stdout'])['items']:
                for container in pod['status'].get('containerStatuses',[]):
                    key=(pod['metadata']['namespace'],pod['metadata']['name'],container['name'])
                    if key not in before:continue
                    old_pod,old=before[key];same_uid=pod['metadata']['uid']==old_pod['metadata']['uid']
                    uids.add(pod['metadata']['uid'])
                    last=container.get('lastState',{}).get('terminated',{})
                    observations.append(dict(source=source,utc=value['utc'],namespace=key[0],pod=key[1],container=key[2],
                        same_pod_uid=same_uid,same_container_id=container.get('containerID')==old.get('containerID'),
                        initial_restarts=old['restartCount'],current_restarts=container['restartCount'],
                        restart_delta=container['restartCount']-old['restartCount'] if same_uid and container['restartCount']>=old['restartCount'] else None,
                        ready=container.get('ready'),running_started_at=container.get('state',{}).get('running',{}).get('startedAt'),
                        last_exit_code=last.get('exitCode'),last_reason=last.get('reason'),last_finished_at=last.get('finishedAt')))
        if results.get('events',{}).get('returncode')==0:
            for event in json.loads(results['events']['stdout'])['items']:
                obj=event.get('involvedObject',{})
                if obj.get('uid') not in uids:continue
                events.append(dict(source=source,snapshot_utc=value['utc'],object=obj.get('name'),uid=obj.get('uid'),
                    reason=event.get('reason'),message=event.get('message'),first_utc=event.get('firstTimestamp'),
                    last_utc=event.get('lastTimestamp'),aggregated_count=event.get('count')))
        for task,result in results.items():
            if not task.startswith('previous_') or result.get('returncode')!=0:continue
            for line in result['stdout'].splitlines():
                if (task,line) in seen:continue
                seen.add((task,line));lower=line.lower()
                patterns=('leaderelection lost','failed to renew lease','apply request took too long','health check error','handler timeout','panic','out of memory')
                selected=[marker for marker in patterns if marker in lower]
                if selected:
                    stamp,_,body=line.partition(' ')
                    logs.append(dict(source=source,component=task.removeprefix('previous_'),utc=stamp,markers=';'.join(selected),line=body))
    csvsave(BASE/'analysis/control-plane-restarts.csv',observations)
    csvsave(BASE/'analysis/control-plane-events.csv',events)
    csvsave(BASE/'analysis/control-plane-log-evidence.csv',logs)
    (BASE/'analysis/control-plane-method.json').write_text(json.dumps(dict(
        method='Compare each preserved snapshot with the initial Stage12 inventory by namespace/Pod/container. Restart deltas require the same Pod UID and nondecreasing counters. Snapshot deltas share one baseline and must not be added across snapshots. Known container changes are distinct from configuration changes.',
        event_limits='Kubernetes aggregated event counts can begin before Stage12 and can repeat a Killing request; they are not a count of new restarts. Exit137 without OOMKilled evidence is not proof of OOM. Previous-container log tails may omit earlier instances. Log marker export is descriptive; raw lines remain available.',
        scope='Original kube-system and go-lab containers only. Observed restarts are disclosed even though no deliberate changes or restarts were applied to those workloads.',
        observation_rows=len(observations),event_rows=len(events),selected_log_rows=len(logs)),indent=2)+'\n')
    print(json.dumps(dict(control_plane_observations=len(observations),events=len(events),selected_log_rows=len(logs))))


if __name__=='__main__':main()
