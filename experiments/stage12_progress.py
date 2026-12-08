"""Read small tails only; do not analyze entire files while a load is running."""
import json,sys,datetime,time
from pathlib import Path
from stage12_analyze import flat,psi
from stage12_status import ready,verified_salvage,verified_failed_recovery,verified_preparation_failure,cleanup_complete
ROOT=Path(__file__).resolve().parents[1];base=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
TAIL_ERRORS=[]
def tail(path,size):
    if not path.exists():return []
    try:
        with path.open('rb') as f:
            f.seek(0,2);length=f.tell();start=max(0,length-size);f.seek(start)
            # Bound a live-file read to the size observed at open, rather than
            # chasing appends. A failed DrvFS read remains explicit evidence.
            data=f.read(length-start)
    except OSError as error:
        TAIL_ERRORS.append(dict(path=str(path),error=repr(error)));return []
    lines=data.splitlines();lines=lines[1:] if length>size else lines
    result=[]
    for line in lines:
        try:result.append(json.loads(line))
        except ValueError:pass
    return result
cases=[p.parent for p in base.glob('*/assignment.json')]
active=[p for p in cases if not (p/'cleanup.json').exists()]
out=dict(completed=sum((p/'complete.json').exists() for p in cases),valid_observations=sum(ready(p) for p in cases),salvaged=sum(verified_salvage(p) for p in cases),
    verified_main_with_failed_recovery=sum(verified_failed_recovery(p) for p in cases),
    verified_preparation_failures=sum(verified_preparation_failure(p) for p in cases),
    recovery_procedure_failures=sum((p/'recovery-failure.json').exists() or verified_failed_recovery(p) for p in cases),
    failed=sum((p/'failure.json').exists() for p in cases),
    cleanup_pending=[p.name for p in cases if (p/'cleanup.json').exists() and not cleanup_complete(p)],active=[])
for p in active:
    events=tail(p/'events.jsonl',64000);r=dict(case=p.name,last_event=events[-1] if events else None)
    phase='recovery' if (p/'recovery-wrapped.jsonl').exists() else 'main'
    r['load_phase']=phase if (p/(phase+'-wrapped.jsonl')).exists() or (p/(phase+'-requests.jsonl')).exists() else 'preparation'
    if (p/'recovery-failure.json').exists():r['recovery_procedure_failed']=True
    loads=tail(p/(phase+'-wrapped.jsonl'),64000) or tail(p/(phase+'-requests.jsonl'),64000)
    requests=[json.loads(v['line']) if v.get('kind')=='request' else v for v in loads if v.get('kind') in (None,'request')]
    if requests:
        r.update(load_elapsed=requests[-1]['elapsed_seconds'],tail_requests=len(requests),tail_failed=sum(bool(v.get('error')) or v['status']!=200 for v in requests))
    samples=tail(p/'diagnostics.jsonl',2*1024*1024)
    if len(samples)<2:samples=tail(p/'diagnostics.jsonl',16*1024*1024)
    if samples:
        d=samples[-1];r.update(diagnostic_utc=d['utc'],collection_seconds=d['collection_seconds'],pg_error=d.get('postgres',{}).get('error'),
            diagnostic_age_monotonic_s=time.monotonic()-d['monotonic'] if 'monotonic' in d else None)
        apps=[]
        for a in d['apps'].values():
            try:apps.append(json.loads(a['/stage12/diagnostics']['body'])['db'])
            except (KeyError,ValueError):pass
        expected=json.loads((p/'assignment.json').read_text())['pods']
        complete=len(apps)==expected
        r.update(api_samples=len(apps),expected_api_samples=expected,pool_open=sum(a['OpenConnections'] for a in apps) if complete else None,
                 pool_in_use=sum(a['InUse'] for a in apps) if complete else None,lifetime_closed=sum(a['MaxLifetimeClosed'] for a in apps) if complete else None)
        host=d.get('host',{})
        r['host_psi']={k:psi(host.get('pressure/'+k,'')).get('some_avg10') for k in ('cpu','memory','io')}
        vm=flat(host.get('vmstat',''));r['host_swap_pages']={k:vm.get(k) for k in ('pswpin','pswpout')}
        mem=flat(host.get('meminfo',''));r['host_memory_mib']={k:round(mem[k]/1024,1) if k in mem else None for k in ('MemAvailable','Cached','AnonPages')}
        if 'body' in d.get('postgres',{}):
            a=d['postgres']['body']['activity'];r['pg_waits']={k:sum(v.get('wait_event_type')==k for v in a) for k in ('Lock','LWLock','IO')}
            r['postmaster_start']=d['postgres']['body']['postmaster_start']
        if len(samples)>1:
            old=samples[-2]
            def pgcpu(frame):
                groups={v['cgroup'] for v in frame['processes'] if v['target']=='postgres' or v['target'].endswith('-pg')}
                return {g:flat(frame['cgroups'][g].get('cpu.stat','')) for g in groups}
            a,b=pgcpu(old),pgcpu(d)
            if a and set(a)==set(b):
                elapsed=d['elapsed']-old['elapsed']
                values={k:sum(b[g].get(k,0)-a[g].get(k,0) for g in a) for k in ('usage_usec','nr_periods','nr_throttled')}
                r['pg_recent_cpu_cores']=values['usage_usec']/1e6/elapsed
                r['pg_recent_throttled_fraction']=values['nr_throttled']/values['nr_periods'] if values['nr_periods'] else None
    statuses=tail(p/'pod-status.jsonl',1024*1024)
    if statuses and 'pods' in statuses[-1]:
        r['container_restarts']={v['metadata']['name']:sum(c['restartCount'] for c in v['status'].get('containerStatuses',[])) for v in statuses[-1]['pods']['items'] if any(c['restartCount'] for c in v['status'].get('containerStatuses',[]))}
    out['active'].append(r)
if TAIL_ERRORS:
    out['monitor_read_errors']=TAIL_ERRORS
    try:
        with (base/'progress-read-errors.jsonl').open('a') as f:
            f.write(json.dumps(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),errors=TAIL_ERRORS))+'\n')
    except OSError as error:out['monitor_error_log_write_error']=repr(error)
if '--compact' in sys.argv:
    out['active']=[{k:v for k,v in r.items() if k in ('case','load_phase','load_elapsed','tail_requests','tail_failed','api_samples','expected_api_samples','pool_in_use','lifetime_closed','pg_recent_cpu_cores','pg_recent_throttled_fraction','container_restarts','pg_error','host_psi','host_memory_mib','recovery_procedure_failed','diagnostic_age_monotonic_s')} for r in out['active']]
    print(json.dumps(out,separators=(',',':')))
else:print(json.dumps(out,indent=2))
