"""Streaming descriptive analysis of Stage12 raw records; no forecast fitting."""
import argparse,collections,csv,datetime,hashlib,json,math,statistics
from pathlib import Path

TCP_EXTENDED=('TCPTimeouts','TCPSynRetrans','ListenOverflows','ListenDrops','TCPBacklogDrop',
              'TCPReqQFullDoCookies','TCPReqQFullDrop','TCPAbortOnMemory','TCPMemoryPressures',
              'TCPAbortOnTimeout','TCPAbortOnData','TCPAbortOnClose')
def read(p):return json.loads(p.read_text(encoding='utf-8-sig'))
def rows(p):
    with p.open(encoding='utf8') as f:
        for line in f:
            try:yield json.loads(line)
            except json.JSONDecodeError:raise ValueError('Incomplete JSON record: '+str(p))
def csvsave(p,rs):
    if not rs:p.write_text('');return
    keys=list(dict.fromkeys(k for r in rs for k in r))
    with p.open('w',newline='') as f:w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(rs)
def quantile(xs,p):
    if not xs:return None
    a=sorted(xs);return a[max(0,math.ceil(p*len(a))-1)]
def flat(s):
    out={}
    for l in s.splitlines():
        x=l.replace(':','').split()
        if len(x)>=2:
            try:out[x[0]]=float(x[1])
            except ValueError:pass
    return out
def net(s):
    out={};ls=s.splitlines()
    for a,b in zip(ls[::2],ls[1::2]):
        names=a.split();values=b.split()
        if not names or not values:continue
        if names[0]!=values[0]:continue
        for k,v in zip(names[1:],values[1:]):out[names[0]+k]=int(v)
    return out
def psi(s):
    d={}
    for l in s.splitlines():
        x=l.split()
        for kv in x[1:]:
            k,sep,v=kv.partition('=')
            if sep:d[x[0]+'_'+k]=float(v)
    return d

def known_sum(values):
    values=list(values)
    return sum(values) if values and all(v is not None for v in values) else None

def number(s):
    try:return float(s)
    except (TypeError,ValueError):return None

def histogram_delta(old,current,key):
    """New events only, preserving unknown/reset histograms as unknown."""
    if not old or set(old)!=set(current):return None,None
    count=0;upper=0
    for name in current:
        a=old[name].get(key);b=current[name].get(key)
        if not a or not b or a.get('buckets')!=b.get('buckets') or len(a.get('counts',[]))!=len(b.get('counts',[])):return None,None
        for i,(before,after) in enumerate(zip(a['counts'],b['counts'])):
            if after<before:return None,None
            delta=after-before;count+=delta
            if delta:
                bound=b['buckets'][i+1]
                if not isinstance(bound,(int,float)):return None,None
                upper=max(upper,bound)
    return count,upper
def utc(s):return datetime.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()

def api_process_births(processes,ticks):
    """The lab process only; a Kubernetes pause process is not the application."""
    if not ticks:return {}
    births=collections.defaultdict(set)
    for process in processes:
        stat=process['files'].get('stat','')
        if '(' not in stat or ')' not in stat:continue
        if stat.split('(',1)[1].rsplit(')',1)[0]!='lab':continue
        fields=stat.rsplit(')',1)[1].split()
        if len(fields)<=19:continue
        try:births[process['target']].add(float(fields[19])/ticks)
        except ValueError:continue
    return {name:next(iter(values)) for name,values in births.items() if len(values)==1}
def http_window(http,start,end):
    h=[r for r in http if start<=r['second']<end]
    requested=sum(r['completed']-r['dropped'] for r in h)
    streak=longest=0;first_healthy_60=None
    for r in h:
        healthy=r['p95_ms'] is not None and r['p95_ms']<200 and r['errors']==0 and r['dropped']==0 and r['scheduled']>0
        streak=streak+1 if healthy else 0;longest=max(longest,streak)
        if streak==60 and first_healthy_60 is None:first_healthy_60=r['second']+1
    return dict(start=start,end=end,http_completed=requested,errors=sum(r['errors'] for r in h),
        error_fraction=sum(r['errors'] for r in h)/requested if requested else None,
        dropped=sum(r['dropped'] for r in h),scheduled=sum(r['scheduled'] for r in h),
        median_1s_p95=statistics.median(r['p95_ms'] for r in h if r['p95_ms'] is not None) if any(r['p95_ms'] is not None for r in h) else None,
        slo_seconds=sum(r['p95_ms'] is not None and r['p95_ms']>=200 for r in h),known_seconds=sum(r['p95_ms'] is not None for r in h),
        successful_completion_to_scheduled_ratio=sum(r['success'] for r in h)/max(1,sum(r['scheduled'] for r in h)),
        longest_healthy_streak_seconds=longest,first_healthy_60_end_second=first_healthy_60)
def analyze(case,phase='main'):
    job=read(case/'assignment.json')
    platform_path=case.parent/'platform-clock-reference.json'
    platform=read(platform_path) if platform_path.exists() else {}
    tick_hz=platform.get('clock_ticks_per_second')
    if phase=='recovery':job=dict(job,duration=job['recovery']['duration'],rates=[job['recovery']['rate']],phase='recovery')
    out=case/('analysis' if phase=='main' else 'analysis-recovery');out.mkdir(exist_ok=True)
    bins=collections.defaultdict(lambda:dict(started=0,scheduled=0,completed=0,success=0,errors=0,dropped=0,lat=[],lag=[]))
    origin=None;latest=0;total=0;mono_lower=None;mono_upper=None
    cohort=dict(scheduled=0,http_completed=0,errors=0,dropped=0,success=0)
    scheduled_batches=collections.Counter();started_millisecond_bins=collections.Counter()
    raw=case/(phase+'-wrapped.jsonl') if (case/(phase+'-wrapped.jsonl')).exists() else case/(phase+'-requests.jsonl')
    for r in rows(raw):
        if r.get('kind')=='clock_start':mono_lower=r['earliest_start_ns']/1e9;continue
        if r.get('kind')=='request':
            record=json.loads(r['line']);upper=r['received_monotonic_ns']/1e9-record['elapsed_seconds']
            mono_upper=upper if mono_upper is None else min(upper,mono_upper);r=record
        total+=1;sec=int(r['elapsed_seconds']);v=bins[sec];v['completed']+=1
        if 0<=r['scheduled_elapsed_seconds']<job['duration']:
            cohort['scheduled']+=1
            scheduled_batches[round(r['scheduled_elapsed_seconds']*1e6)]+=1
            if r.get('error')=='scheduler_dropped':cohort['dropped']+=1
            else:
                started_millisecond_bins[int(r['started_elapsed_seconds']*1000)]+=1
                cohort['http_completed']+=1
                failed=r['status']!=200 or bool(r.get('error'))
                cohort['errors']+=int(failed);cohort['success']+=int(not failed)
        if r.get('error')=='scheduler_dropped':v['dropped']+=1
        else:
            v['lat'].append(r['latency_ms']);v['success']+=int(r['status']==200 and not r.get('error'));v['errors']+=int(r['status']!=200 or bool(r.get('error')))
            bins[int(r['started_elapsed_seconds'])]['started']+=1
            v['lag'].append(r['started_elapsed_seconds']-r['scheduled_elapsed_seconds'])
            if origin is None:origin=utc(r['started_utc'])-r['started_elapsed_seconds']
        bins[int(r['scheduled_elapsed_seconds'])]['scheduled']+=1;latest=max(latest,r['elapsed_seconds'])
    http=[]
    for sec in range(math.ceil(latest)):
        v=bins[sec];http.append(dict(second=sec,scheduled=v['scheduled'],started=v['started'],completed=v['completed'],success=v['success'],errors=v['errors'],dropped=v['dropped'],p50_ms=quantile(v['lat'],.5),p95_ms=quantile(v['lat'],.95),p99_ms=quantile(v['lat'],.99),mean_ms=statistics.mean(v['lat']) if v['lat'] else None,lag_p95_s=quantile(v['lag'],.95)))
    csvsave(out/'http-1s.csv',http)
    mono_origin=(mono_lower+mono_upper)/2 if mono_lower is not None and mono_upper is not None else None
    if mono_origin is not None:
        assert 0<=mono_upper-mono_lower<.1,'Clock origin uncertainty exceeds 100ms'
        (out/'clock-anchor.json').write_text(json.dumps(dict(lower=mono_lower,upper=mono_upper,origin=mono_origin,uncertainty=(mono_upper-mono_lower)/2),indent=2)+'\n')
    diag=[];previous=None;states=collections.Counter();phase_states=collections.Counter();main_backend_sessions=set();pg_starts=set();observed_backend_pids=set();probe_origin=None;raw_origin=None
    for r in rows(case/'diagnostics.jsonl'):
        if probe_origin is None:probe_origin=utc(r['utc'])-r['elapsed']
        aligned=r['monotonic']-mono_origin if mono_origin is not None and 'monotonic' in r else probe_origin+r['elapsed']-origin
        sample=dict(seconds=aligned,elapsed=r['elapsed'],collection_seconds=r['collection_seconds'],utc_monotonic_drift_s=utc(r['utc'])-probe_origin-r['elapsed'])
        if 'monotonic_raw' in r:
            if raw_origin is None:raw_origin=r['monotonic_raw']-r['elapsed']
            sample['raw_monotonic_drift_s']=r['monotonic_raw']-raw_origin-r['elapsed']
        procs=r['processes'];pgcg={p['cgroup'] for p in procs if p['target']=='postgres' or p['target'].endswith('-pg')}
        births=api_process_births(procs,tick_hz)
        sample['api_process_births_known']=len(births)
        ages=[r['monotonic']-birth for birth in births.values()] if 'monotonic' in r else []
        complete_age=len(ages)==job['pods'] and min(ages,default=-1)>=0
        for key,fn in (('min',min),('median',statistics.median),('max',max)):
            sample['api_process_age_approx_'+key+'_s']=fn(ages) if complete_age else None
        apicg={p['cgroup'] for p in procs if p['cgroup'] not in pgcg}
        counter={}
        for kind,groups in (('pg',pgcg),('api',apicg)):
            c=[r['cgroups'][g] for g in groups]
            sample[kind+'_cgroups']=len(groups)
            process_states=[];process_ids=set();identities_complete=True
            for process in procs:
                if process['cgroup'] not in groups:continue
                stat=process['files'].get('stat','')
                if ')' in stat:
                    tail=stat.rsplit(')',1)[1].split()
                    if tail:process_states.append(tail[0])
                    if len(tail)>19:process_ids.add((process['pid'],tail[19]))
                    else:identities_complete=False
                else:identities_complete=False
            counter[kind+'_process_ids']=process_ids if process_ids and identities_complete else None
            sample[kind+'_processes_state_known']=len(process_states)
            sample[kind+'_processes_runnable']=process_states.count('R') if process_states else None
            sample[kind+'_processes_uninterruptible']=process_states.count('D') if process_states else None
            sample[kind+'_memory_bytes']=known_sum(number(x.get('memory.current')) for x in c)
            sample[kind+'_swap_bytes']=known_sum(number(x.get('memory.swap.current')) for x in c)
            for key in ('anon','file','shmem','slab','file_dirty','file_writeback'):
                sample[kind+'_memory_'+key+'_bytes']=known_sum(flat(x.get('memory.stat','')).get(key) for x in c)
            for key in ('usage_usec','nr_periods','nr_throttled','throttled_usec'):
                counter[kind+'_'+key]={g:flat(r['cgroups'][g].get('cpu.stat','')).get(key) for g in groups}
            counter[kind+'_major_faults']={g:flat(r['cgroups'][g].get('memory.stat','')).get('pgmajfault') for g in groups}
            for resource in ('cpu','memory','io'):
                values=[psi(x.get(resource+'.pressure','')).get('some_avg10') for x in c]
                sample[kind+'_'+resource+'_psi_some_avg10']=max(values) if values and all(v is not None for v in values) else None
            sample[kind+'_oom_kill']=known_sum(flat(x.get('memory.events','')).get('oom_kill') for x in c)
        host=r['host'];vm=flat(host['vmstat']);sample.update(host_swap_used_kb=flat(host['meminfo']).get('SwapTotal',0)-flat(host['meminfo']).get('SwapFree',0),host_pswpin=vm.get('pswpin'),host_pswpout=vm.get('pswpout'))
        mem=flat(host['meminfo'])
        for key in ('MemTotal','MemFree','MemAvailable','Buffers','Cached','SwapCached','AnonPages','Shmem','Slab','SReclaimable','Dirty','Writeback','Committed_AS'):
            sample['host_memory_'+key+'_kb']=mem.get(key)
        for k in ('cpu','memory','io'):sample['host_'+k+'_psi_some_avg10']=psi(host['pressure/'+k]).get('some_avg10')
        pg=r.get('postgres',{});sample['pg_sample_ok']='body' in pg;sample['pg_collection_seconds']=pg['seconds']
        if 'body' in pg:
            a=pg['body']['activity'];pg_starts.add(pg['body']['postmaster_start'])
            sample['postmaster_start']=pg['body']['postmaster_start']
            clients=[v for v in a if v.get('state') is not None];observed_backend_pids.update(v['pid'] for v in clients)
            sample.update(pg_backends=len(clients),pg_active=sum(v['state']=='active' for v in clients),pg_blocked=sum(bool(v['blockers']) for v in a),pg_lock_wait=sum(v['wait_event_type']=='Lock' for v in a),pg_lwlock_wait=sum(v['wait_event_type']=='LWLock' for v in a),pg_io_wait=sum(v['wait_event_type']=='IO' for v in a))
            ages=[utc(pg['body']['server_time'])-utc(v['backend_start']) for v in clients if v.get('backend_start')]
            sample['pg_backend_age_min_s']=min(ages) if ages else None
            sample['pg_backend_age_median_s']=statistics.median(ages) if ages else None
            sample['pg_backend_age_max_s']=max(ages) if ages else None
            for key in ('xact_commit','xact_rollback','blks_read','blks_hit','temp_files','temp_bytes','deadlocks','conflicts','blk_read_time','blk_write_time','sessions','sessions_abandoned','sessions_fatal','sessions_killed'):
                sample['pg_database_'+key]=pg['body'].get('database',{}).get(key)
            measured_phase='before_measured_phase' if aligned<0 else 'measured_phase' if aligned<job['duration'] else 'after_measured_phase'
            for v in clients:
                key=(v.get('state'),v.get('wait_event_type'),v.get('wait_event'))
                states[key]+=1;phase_states[(measured_phase,)+key]+=1
                if measured_phase=='measured_phase':main_backend_sessions.add((pg['body']['postmaster_start'],v['pid'],v.get('backend_start')))
        runtime=[];db=[];metrics=[];runtime_map={}
        for name,app in r['apps'].items():
            try:
                d=json.loads(app['/stage12/diagnostics']['body']);m=flat(app['/metrics']['body'])
                runtime_value=d['runtime'];db_value=d['db']
                runtime.append(runtime_value);db.append(db_value);metrics.append(m)
                runtime_map[name]=runtime_value
            except (KeyError,json.JSONDecodeError):pass
        sample['api_samples']=len(runtime)
        for k in ('OpenConnections','InUse','Idle','WaitCount','WaitDuration','MaxLifetimeClosed','MaxIdleClosed','MaxIdleTimeClosed'):sample['db_'+k]=sum(a.get(k,0) for a in db)
        for k in ('api_active_requests','api_requests_total','api_errors_total','api_db_acquire_errors_total','api_db_query_errors_total','api_db_tcp_rtt_errors_total','api_db_server_clock_errors_total'):sample[k]=sum(a.get(k,0) for a in metrics)
        for key in ('api_db_acquire_seconds','api_db_query_roundtrip_seconds','api_db_server_seconds','api_db_tcp_rtt_seconds'):
            for suffix in ('sum','count'):sample[key+'_'+suffix]=sum(a.get(key+'_'+suffix,0) for a in metrics)
        for k,name in (('/sched/goroutines:goroutines','goroutines'),('/gc/heap/live:bytes','heap_live_bytes'),('/gc/cycles/total:gc-cycles','gc_cycles'),('/cpu/classes/gc/total:cpu-seconds','gc_cpu_seconds'),('/gc/heap/allocs:bytes','heap_alloc_bytes')):sample['go_'+name]=sum(v.get(k,0) for v in runtime)
        for key,label in (('/gc/heap/live:bytes','heap_live_bytes_per_api'),('/gc/gomemlimit:bytes','memory_limit_bytes_per_api')):
            values=[v[key] for v in runtime if key in v]
            sample['go_'+label+'_min']=min(values) if len(values)==job['pods'] else None
            sample['go_'+label+'_max']=max(values) if len(values)==job['pods'] else None
        limiters=[v['/gc/limiter/last-enabled:gc-cycle'] for v in runtime if '/gc/limiter/last-enabled:gc-cycle' in v]
        sample['go_gc_limiter_ever_enabled_api_count']=sum(v>0 for v in limiters) if len(limiters)==job['pods'] else None
        procs=[v['/sched/gomaxprocs:threads'] for v in runtime if '/sched/gomaxprocs:threads' in v]
        sample['go_gomaxprocs_min']=min(procs) if len(procs)==job['pods'] else None
        sample['go_gomaxprocs_max']=max(procs) if len(procs)==job['pods'] else None
        sample['go_gc_pause_observed_max_bound_s']=None
        bounds=[]
        for v in runtime:
            h=v.get('/gc/pauses:seconds',{})
            for i,n in enumerate(h.get('counts',[])):
                if n and isinstance(h['buckets'][i+1],(int,float)):bounds.append(h['buckets'][i+1])
        if bounds:sample['go_gc_pause_observed_max_bound_s']=max(bounds)
        if len(runtime)!=job['pods']:
            # An observed subset is not the aggregate of the entire application.
            for key in list(sample):
                if key.startswith(('db_','go_','api_db_')) or key in ('api_active_requests','api_requests_total','api_errors_total'):
                    sample[key]=None
        retrans={k:net(v['files'].get('snmp','')).get('Tcp:RetransSegs') for k,v in r['networks'].items()}
        sample['tcp_namespaces_observed']=len(retrans)
        sample['tcp_namespaces_expected']=1 if job.get('environment')=='linux' else job['pods']+1
        counter['retrans']=retrans
        counter['probe_namespace_retrans']=net(host.get('net/snmp','')).get('Tcp:RetransSegs')
        counter['network_extended']={ns:net(v['files'].get('netstat','')) for ns,v in r['networks'].items()}
        counter['probe_extended']=net(host.get('net/netstat',''))
        counter['host_cpu_ticks']=list(map(int,host['stat'].splitlines()[0].split()[1:9]))
        counter['host_swap']={k:vm.get(k) for k in ('pswpin','pswpout')}
        counter['go_runtime']=runtime_map
        if previous:
            seconds=r['elapsed']-previous[0]
            for kind in ('pg','api'):
                ds={}
                continuous=True
                for k in ('usage_usec','nr_periods','nr_throttled','throttled_usec'):
                    key=kind+'_'+k;old=previous[1][key];cur=counter[key]
                    continuous=continuous and bool(old) and set(old)==set(cur) and all(cur[g] is not None and old[g] is not None and cur[g]>=old[g] for g in cur)
                    ds[k]=sum(v-old[g] for g,v in cur.items() if g in old and v is not None and old[g] is not None and v>=old[g])
                sample[kind+'_counter_continuity']=continuous
                sample[kind+'_cores']=ds['usage_usec']/1e6/seconds if continuous else None
                sample[kind+'_throttle_period_fraction']=ds['nr_throttled']/ds['nr_periods'] if continuous and ds['nr_periods'] else None
                sample[kind+'_throttled_s_per_s']=ds['throttled_usec']/1e6/seconds if continuous else None
                cur=counter[kind+'_major_faults'];old=previous[1][kind+'_major_faults']
                identities=counter[kind+'_process_ids']
                same_processes=identities is not None and identities==previous[1][kind+'_process_ids']
                sample[kind+'_process_identity_continuity']=same_processes
                # memory.stat pgmajfault is cumulative per cgroup, not a sum of
                # the currently alive processes. Backend churn does not reset it.
                sample[kind+'_major_faults_delta']=sum(cur[g]-old[g] for g in cur) if continuous and all(cur[g] is not None and old[g] is not None and cur[g]>=old[g] for g in cur) else None
            old=previous[1]['retrans']
            continuous=len(retrans)==sample['tcp_namespaces_expected'] and set(old)==set(retrans) and all(v is not None and old[g] is not None and v>=old[g] for g,v in retrans.items())
            sample['tcp_counter_continuity']=continuous
            sample['tcp_retrans_delta']=sum(v-old[g] for g,v in retrans.items()) if continuous else None
            cur=counter['probe_namespace_retrans'];old=previous[1]['probe_namespace_retrans']
            sample['probe_namespace_tcp_retrans_delta']=cur-old if cur is not None and old is not None and cur>=old else None
            current_networks=counter['network_extended'];old_networks=previous[1]['network_extended']
            same_namespaces=len(current_networks)==sample['tcp_namespaces_expected'] and set(current_networks)==set(old_networks)
            for name in TCP_EXTENDED:
                key='TcpExt:'+name
                pairs=[(old_networks.get(ns,{}).get(key),v.get(key)) for ns,v in current_networks.items()]
                valid=same_namespaces and all(a is not None and b is not None and b>=a for a,b in pairs)
                sample['tcp_'+name+'_delta']=sum(b-a for a,b in pairs) if valid else None
                a=previous[1]['probe_extended'].get(key);b=counter['probe_extended'].get(key)
                sample['probe_namespace_tcp_'+name+'_delta']=b-a if a is not None and b is not None and b>=a else None
            ticks=[b-a for a,b in zip(previous[1]['host_cpu_ticks'],counter['host_cpu_ticks'])];total_ticks=sum(ticks)
            if total_ticks>0:sample.update(host_cpu_busy_fraction=(total_ticks-ticks[3]-ticks[4])/total_ticks,host_cpu_iowait_fraction=ticks[4]/total_ticks,host_cpu_steal_fraction=ticks[7]/total_ticks)
            for key in ('pswpin','pswpout'):
                cur=counter['host_swap'][key];old=previous[1]['host_swap'][key]
                sample['host_'+key+'_delta']=cur-old if cur is not None and old is not None and cur>=old else None
            if diag and sample.get('postmaster_start') and sample.get('postmaster_start')==diag[-1].get('postmaster_start'):
                for key in list(sample):
                    if not key.startswith('pg_database_'):continue
                    cur=sample[key];old=diag[-1].get(key)
                    sample[key+'_delta']=cur-old if cur is not None and old is not None and cur>=old else None
            if diag and sample.get('api_counter_continuity') and diag[-1]['api_samples']==len(runtime)==job['pods']:
                for key,label in (('/gc/pauses:seconds','gc_pause'),('/sched/latencies:seconds','scheduler_latency')):
                    count,bound=histogram_delta(previous[1]['go_runtime'],runtime_map,key)
                    sample['go_'+label+'_new_count']=count
                    sample['go_'+label+'_new_max_bound_s']=bound
                for key in ('db_WaitCount','db_WaitDuration','db_MaxLifetimeClosed','go_gc_cycles','go_gc_cpu_seconds','go_heap_alloc_bytes',
                            'api_requests_total','api_errors_total','api_db_acquire_errors_total','api_db_query_errors_total',
                            'api_db_tcp_rtt_errors_total','api_db_server_clock_errors_total'):
                    delta=sample[key]-diag[-1][key]
                    sample[key+'_delta']=delta if delta>=0 else None
                sample['db_wait_seconds_per_second']=sample['db_WaitDuration_delta']/1e9/seconds if sample['db_WaitDuration_delta'] is not None else None
                for key in ('api_db_acquire_seconds','api_db_query_roundtrip_seconds','api_db_server_seconds','api_db_tcp_rtt_seconds'):
                    count=sample[key+'_count']-diag[-1][key+'_count'];value=sample[key+'_sum']-diag[-1][key+'_sum']
                    sample[key+'_interval_count']=count if count>=0 else None
                    sample[key+'_interval_mean_ms']=1000*value/count if count>0 and value>=0 else None
        diag.append(sample);previous=(r['elapsed'],counter)
    csvsave(out/'diagnostics.csv',diag)
    csvsave(out/'pg-wait-samples.csv',[dict(state=k[0],wait_type=k[1],wait_event=k[2],samples=v) for k,v in states.items()])
    csvsave(out/'pg-wait-samples-by-phase.csv',[dict(phase=k[0],state=k[1],wait_type=k[2],wait_event=k[3],backend_snapshot_appearances=v) for k,v in phase_states.items()])
    (out/'pg-wait-samples-method.json').write_text(json.dumps(dict(
        measured_phase_duration=job['duration'],observed_backend_sessions_in_measured_phase=len(main_backend_sessions),
        method='The existing pg-wait-samples.csv covers all diagnostic recording, including preparation. The additional by-phase CSV separates snapshots before/during/after the aligned measured phase. Counts are backend snapshot appearances, not distinct lock events or seconds. The collector query excludes its own backend. Distinct observed session identities combine postmaster start, PID and backend start; short-lived sessions between snapshots may be missed. Failed PG samples do not imply absence of locks.'),indent=2)+'\n')
    h=[r for r in http if 12<=r['second']<job['duration']];d=[r for r in diag if 12<=r['seconds']<job['duration']]
    med=lambda key:statistics.median([r[key] for r in d if r.get(key) is not None]) if any(r.get(key) is not None for r in d) else None
    mx=lambda key:max((r[key] for r in d if r.get(key) is not None),default=None)
    observed_sum=lambda key:sum(r[key] for r in d if r.get(key) is not None) if any(r.get(key) is not None for r in d) else None
    windows=[dict(window='full',**http_window(http,0,job['duration'])),dict(window='after_12s',**http_window(http,12,job['duration']))]
    if job['duration']>=30:windows.append(dict(window='stage11_baseline_12_30',**http_window(http,12,30)))
    if len(job['rates'])>1:
        windows.extend(dict(window='step_'+str(i),rate_per_pod=rate,**http_window(http,i*job['step'],min(job['duration'],(i+1)*job['step']))) for i,rate in enumerate(job['rates']))
    if job['duration']>=300:
        windows.extend(dict(window='minute_'+str(i//60),**http_window(http,i,min(job['duration'],i+60))) for i in range(0,job['duration'],60))
    csvsave(out/'http-windows.csv',windows)
    cohort['error_fraction']=cohort['errors']/cohort['http_completed'] if cohort['http_completed'] else None
    cohort['success_fraction']=cohort['success']/cohort['scheduled'] if cohort['scheduled'] else None
    pattern=dict(scheduled_groups_microsecond_resolution=len(scheduled_batches),
        scheduled_batch_size_median=statistics.median(scheduled_batches.values()) if scheduled_batches else None,
        scheduled_batch_size_max=max(scheduled_batches.values(),default=None),
        started_requests_per_1ms_nonempty_bin_p95=quantile(list(started_millisecond_bins.values()),.95),
        started_requests_per_1ms_bin_max=max(started_millisecond_bins.values(),default=None),
        interpretation='The preserved generator schedules each target from a shared start, with no phase jitter and HTTP keepalive disabled. Pod-count comparisons therefore also vary batch size at fixed total RPS. Started 1ms bins are descriptive, not a forecast or a Poisson assumption.')
    (out/'load-pattern.json').write_text(json.dumps(pattern,indent=2)+'\n')
    (out/'process-age-method.json').write_text(json.dumps(dict(clock_ticks_per_second=tick_hz,
        reference=str(platform_path),method='API executable comm=lab only; /proc/PID/stat field 22 divided by sysconf CLK_TCK. Approximate age is sample CLOCK_MONOTONIC minus process start since boot. Independent BOOTTIME/MONOTONIC records must be checked for suspend offset. Tick resolution and non-atomic collection bound precision; pause sandboxes excluded. Incomplete application coverage stays unknown.',
        source='https://man7.org/linux/man-pages/man5/proc_pid_stat.5.html'),indent=2)+'\n')
    result=dict(name=case.name,**{k:v for k,v in job.items() if k!='name'},requests=total,duration_observed=latest,
        **{k:v for k,v in windows[1].items() if k not in ('window','start','end')},full_window=windows[0],scheduled_cohort=cohort,
        pg_cores_median=med('pg_cores'),pg_throttle_period_fraction_median=med('pg_throttle_period_fraction'),pg_psi_cpu_median=med('pg_cpu_psi_some_avg10'),
        host_psi_cpu_median=med('host_cpu_psi_some_avg10'),host_psi_memory_max=mx('host_memory_psi_some_avg10'),host_psi_io_max=mx('host_io_psi_some_avg10'),
        host_cpu_busy_median=med('host_cpu_busy_fraction'),host_cpu_steal_max=mx('host_cpu_steal_fraction'),clock_drift_max_s=max((abs(r['utc_monotonic_drift_s']) for r in diag),default=None),
        pg_lock_wait_max=mx('pg_lock_wait'),pg_lwlock_wait_max=mx('pg_lwlock_wait'),pg_blocked_max=mx('pg_blocked'),
        go_goroutines_max=mx('go_goroutines'),go_gc_pause_max_bound_s=mx('go_gc_pause_observed_max_bound_s'),go_heap_live_bytes_max=mx('go_heap_live_bytes'),
        pg_swap_bytes_max=mx('pg_swap_bytes'),api_swap_bytes_max=mx('api_swap_bytes'),pg_oom_kill_max=mx('pg_oom_kill'),api_oom_kill_max=mx('api_oom_kill'),
        host_swap_used_kb_max=mx('host_swap_used_kb'),host_swap_in_pages=observed_sum('host_pswpin_delta'),host_swap_out_pages=observed_sum('host_pswpout_delta'),
        host_swap_in_known_samples=sum(r.get('host_pswpin_delta') is not None for r in d),host_swap_out_known_samples=sum(r.get('host_pswpout_delta') is not None for r in d),
        pg_postmaster_instances_all_recording=len(pg_starts),pg_postmaster_instances=len({r['postmaster_start'] for r in diag if 0<=r['seconds']<job['duration'] and r.get('postmaster_start')}),observed_backend_pids_all_recording=len(observed_backend_pids),tcp_retrans_delta=observed_sum('tcp_retrans_delta'),tcp_counter_known_samples=sum(r.get('tcp_retrans_delta') is not None for r in d),probe_namespace_tcp_retrans_delta=observed_sum('probe_namespace_tcp_retrans_delta'),api_samples_min=min((r['api_samples'] for r in d),default=None),
        pg_sample_fraction=sum(r['pg_sample_ok'] for r in d)/len(d) if d else None,
        api_complete_sample_fraction=sum(r['api_samples']==job['pods'] for r in d)/len(d) if d else None,
        db_max_lifetime_closed_delta=observed_sum('db_MaxLifetimeClosed_delta'),db_lifetime_counter_known_samples=sum(r.get('db_MaxLifetimeClosed_delta') is not None for r in d),db_wait_seconds_per_second_max=mx('db_wait_seconds_per_second'))
    (out/'summary.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result),flush=True);return result
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('cases',type=Path,nargs='+');a=p.parse_args()
    for c in a.cases:
        analyze(c)
        if (c/'recovery-complete.json').exists():analyze(c,'recovery')
        from stage12_log_evidence import extract
        extract(c)
