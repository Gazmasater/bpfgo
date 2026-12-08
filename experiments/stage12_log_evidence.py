"""Extract exact PostgreSQL log events; UTC alignment is not used as precise causal timing."""
import collections,datetime,json,re
from pathlib import Path
from stage12_analyze import csvsave,read

pattern=re.compile(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?) UTC \[(\d+)\] ([A-Z]+):\s+(.*)')
types={'connection received:':'connect_received','connection authorized:':'connect_authorized',
       'disconnection:':'disconnect','canceling statement due to user request':'query_cancel',
       'terminating connection due to administrator command':'admin_termination',
       'received fast shutdown request':'fast_shutdown','database system is ready to accept connections':'server_ready',
       'could not receive data from client':'client_receive_error','unexpected EOF on client connection':'client_eof',
       'too many clients already':'connection_limit','remaining connection slots are reserved':'reserved_connection_slots',
       'deadlock detected':'deadlock','out of memory':'out_of_memory','could not send data to client':'client_send_error',
       'checkpoint starting:':'checkpoint_start','checkpoint complete:':'checkpoint_complete'}

def extract(case):
    out=case/'analysis';out.mkdir(exist_ok=True)
    files=list(case.glob('postgres*.log'))+list(case.glob('*-pg.log'))+list(case.glob('*-pg.service.log'))
    supplemental_folder=None
    if (case/'cleanup-recovery.json').exists():
        recovered=read(case/'cleanup-recovery.json')
        if recovered.get('ok'):
            supplemental_folder=(case.parent/recovered['evidence']).resolve()
            assert supplemental_folder.is_relative_to(case.parent.resolve())
            files+=list(supplemental_folder.glob('postgres*.log'))
    seen=set();events=[]
    for p in sorted(files):
        for line in p.open(encoding='utf8',errors='replace'):
            m=pattern.search(line)
            if not m:continue
            stamp,pid,severity,message=m.groups();key=(stamp,pid,severity,message)
            if key in seen:continue
            seen.add(key)
            event=next((v for k,v in types.items() if k in message),None)
            if event is None and severity not in ('ERROR','FATAL','PANIC'):continue
            app=re.search(r'application_name=([^\s]+)',message)
            events.append(dict(utc=stamp.replace(' ','T')+'Z',pid=int(pid),event=event or severity.lower(),
                application_name=app.group(1) if app else None,severity=severity,message=message,source=str(p.relative_to(case.parent))))
    csvsave(out/'postgres-log-events.csv',events)
    counts=collections.Counter((e['event'],e['application_name']) for e in events)
    summary=[dict(event=k[0],application_name=k[1],count=v) for k,v in sorted(counts.items(),key=lambda x:str(x[0]))]
    csvsave(out/'postgres-log-counts.csv',summary)
    events_path=case/'events-after.json'
    if not events_path.exists() and (case/'cleanup-recovery.json').exists():
        recovery=read(case/'cleanup-recovery.json')
        if recovery.get('ok'):
            recovered=(case.parent/recovery['evidence']/'events-after.json').resolve()
            assert recovered.is_relative_to(case.parent.resolve())
            events_path=recovered
    scoped=[]
    if events_path.exists():
        uids=set()
        for label in ('start','after','pre-recovery','recovery-start','recovery-end','recovery-failed'):
            path=case/('pods-'+label+'.json')
            if path.exists():uids.update(p['metadata']['uid'] for p in read(path)['items'])
        for event in read(events_path)['items']:
            obj=event.get('involvedObject',{})
            if obj.get('uid') not in uids:continue
            scoped.append(dict(object=obj.get('name'),uid=obj['uid'],reason=event.get('reason'),message=event.get('message'),
                count=event.get('count'),first_utc=event.get('firstTimestamp'),last_utc=event.get('lastTimestamp'),type=event.get('type')))
        csvsave(out/'kubernetes-events.csv',scoped)
    (out/'log-evidence-method.json').write_text(json.dumps(dict(
        postgres_log_files=[str(p.relative_to(case.parent)) for p in sorted(files)],postgres_logs_available=bool(files),
        supplemental_cleanup_folder=str(supplemental_folder) if supplemental_folder else None,
        pg_event_records=len(events),kubernetes_events_source=str(events_path) if events_path.exists() else None,
        scoped_kubernetes_event_records=len(scoped),
        limitations='No log files means unavailable evidence, not zero errors. Kubernetes events are filtered by recorded Pod UID. Post-recovery capture is separate from original failed cleanup. Event first/last timestamps and aggregated counts are not an exact restart timeline. Current/previous PG logs can omit older restarted instances. Exact duplicate PostgreSQL log entries are removed.'),indent=2)+'\n')
    return summary

if __name__=='__main__':
    import sys
    for c in sys.argv[1:]:print(json.dumps(dict(case=c,counts=extract(Path(c)))))
