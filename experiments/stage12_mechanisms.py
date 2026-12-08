"""Descriptive phase summaries; event association is not a causal or forecast score."""
import csv,json,statistics
from pathlib import Path
from stage12_analyze import csvsave,read,http_window,TCP_EXTENDED
from stage12_summarize import BASE
from stage12_status import ready

def numeric_rows(path):
    with path.open() as f:
        return [{k:(None if v=='' else True if v=='True' else False if v=='False' else v if k=='postmaster_start' else float(v)) for k,v in r.items()} for r in csv.DictReader(f)]

METRICS=('pg_cores','api_cores','api_process_age_approx_min_s','api_process_age_approx_median_s','api_process_age_approx_max_s','pg_throttle_period_fraction','api_throttle_period_fraction',
    'pg_cpu_psi_some_avg10','api_cpu_psi_some_avg10','pg_memory_psi_some_avg10','api_memory_psi_some_avg10',
    'pg_io_psi_some_avg10','api_io_psi_some_avg10','host_cpu_busy_fraction','host_cpu_iowait_fraction','host_cpu_steal_fraction',
    'host_cpu_psi_some_avg10','host_memory_psi_some_avg10','host_io_psi_some_avg10',
    'pg_memory_bytes','api_memory_bytes','pg_swap_bytes','api_swap_bytes','host_swap_used_kb',
    'pg_oom_kill','api_oom_kill','pg_processes_runnable','api_processes_runnable',
    'pg_processes_uninterruptible','api_processes_uninterruptible',
    'pg_backends','pg_active','pg_blocked','pg_lock_wait','pg_lwlock_wait','pg_io_wait',
    'pg_backend_age_min_s','pg_backend_age_median_s','pg_backend_age_max_s',
    'db_OpenConnections','db_InUse','db_Idle','db_wait_seconds_per_second','api_active_requests',
    'go_goroutines','go_gomaxprocs_min','go_gomaxprocs_max','go_gc_pause_observed_max_bound_s','go_gc_pause_new_max_bound_s','go_scheduler_latency_new_max_bound_s','go_heap_live_bytes',
    'go_heap_live_bytes_per_api_max','go_memory_limit_bytes_per_api_min','go_memory_limit_bytes_per_api_max','go_gc_limiter_ever_enabled_api_count',
    'api_db_acquire_seconds_interval_mean_ms','api_db_query_roundtrip_seconds_interval_mean_ms',
    'api_db_server_seconds_interval_mean_ms','api_db_tcp_rtt_seconds_interval_mean_ms','collection_seconds')+tuple(
    'host_memory_'+k+'_kb' for k in ('MemFree','MemAvailable','Cached','AnonPages','Slab','SReclaimable','Dirty','Writeback'))+tuple(
    kind+'_memory_'+k+'_bytes' for kind in ('pg','api') for k in ('anon','file','shmem','slab','file_dirty','file_writeback'))
COUNTERS=('db_WaitCount_delta','db_MaxLifetimeClosed_delta','go_gc_cycles_delta','go_gc_cpu_seconds_delta',
    'go_heap_alloc_bytes_delta','go_gc_pause_new_count','go_scheduler_latency_new_count','host_pswpin_delta','host_pswpout_delta','pg_major_faults_delta','api_major_faults_delta',
    'tcp_retrans_delta','probe_namespace_tcp_retrans_delta',
    'api_requests_total_delta','api_errors_total_delta','api_db_acquire_errors_total_delta','api_db_query_errors_total_delta',
    'api_db_tcp_rtt_errors_total_delta','api_db_server_clock_errors_total_delta',
    'api_db_acquire_seconds_interval_count','api_db_query_roundtrip_seconds_interval_count',
    'api_db_server_seconds_interval_count','api_db_tcp_rtt_seconds_interval_count')+tuple('pg_database_'+k+'_delta' for k in (
    'xact_commit','xact_rollback','blks_read','blks_hit','temp_files','temp_bytes','deadlocks','conflicts',
    'blk_read_time','blk_write_time','sessions','sessions_abandoned','sessions_fatal','sessions_killed'))
COUNTERS+=tuple(prefix+name+'_delta' for prefix in ('tcp_','probe_namespace_tcp_') for name in TCP_EXTENDED)

def degradation_episodes(http,duration,total_rps):
    """Retrospective recovery validation, never a forecast. Right censor at load end."""
    result=[];episode=None;healthy=[]
    for row in http:
        if not 0<=row['second']<duration:continue
        bad=(row['p95_ms'] is not None and row['p95_ms']>=200) or row['errors']>0 or row['dropped']>0
        if bad:
            if episode is None:episode=dict(onset_s=row['second'])
            episode['last_bad_s']=row['second'];healthy=[]
        elif episode is not None:
            if row['p95_ms'] is None or row['scheduled']<=0:healthy=[];continue
            if healthy and row['second']!=healthy[-1]['second']+1:healthy=[]
            healthy.append(row);healthy=healthy[-60:]
            if len(healthy)==60:
                ratios={k:sum(r[k] for r in healthy)/(60*total_rps) for k in ('scheduled','started','success')}
                if min(ratios.values())<.95:continue
                result.append(dict(**episode,recovery_start_s=healthy[0]['second'],validated_end_s=row['second']+1,
                    recovery_time_s=healthy[0]['second']-episode['onset_s'],right_censored=False,
                    observed_followup_s=row['second']+1-episode['onset_s'],**{k+'_ratio_in_validation':v for k,v in ratios.items()}))
                episode=None;healthy=[]
    if episode is not None:
        result.append(dict(**episode,recovery_start_s=None,validated_end_s=None,recovery_time_s=None,
            right_censored=True,observed_followup_s=duration-episode['onset_s']))
    return result

def diagnostics_window(rows,start,end,pods):
    d=[r for r in rows if start<=r['seconds']<end]
    result=dict(diagnostic_samples=len(d),api_complete_samples=sum(r.get('api_samples')==pods for r in d),
                pg_valid_samples=sum(r.get('pg_sample_ok') is True for r in d))
    for key in METRICS:
        a=[r[key] for r in d if r.get(key) is not None]
        result[key+'_known_samples']=len(a)
        result[key+'_median']=statistics.median(a) if a else None
        result[key+'_max']=max(a) if a else None
    for key in COUNTERS:
        a=[r[key] for r in d if r.get(key) is not None]
        result[key+'_known_samples']=len(a)
        result[key+'_sum']=sum(a) if a else None
    for key in ('db_InUse','db_OpenConnections','go_goroutines','go_heap_live_bytes','pg_memory_bytes','api_memory_bytes',
                'host_memory_MemAvailable_kb','host_memory_Cached_kb','host_memory_AnonPages_kb'):
        a=[r[key] for r in d if r.get(key) is not None]
        result[key+'_first']=a[0] if a else None;result[key+'_last']=a[-1] if a else None
    return result

def main():
    phases=[];events=[];episodes=[]
    for case in sorted(BASE.iterdir()):
        if not case.is_dir() or not ready(case):continue
        job=read(case/'assignment.json')
        for phase in ('main','recovery'):
            folder=case/('analysis' if phase=='main' else 'analysis-recovery')
            if not (folder/'summary.json').exists():continue
            duration=job['duration'] if phase=='main' else job['recovery']['duration']
            http=numeric_rows(folder/'http-1s.csv');diag=numeric_rows(folder/'diagnostics.csv')
            rates=job['rates'] if phase=='main' else [job['recovery']['rate']]
            if len(rates)==1:
                for i,episode in enumerate(degradation_episodes(http,duration,rates[0]*job['pods'])):
                    end=episode['validated_end_s'] if episode['validated_end_s'] is not None else duration
                    episodes.append(dict(name=case.name,phase=phase,episode=i,**episode,
                        **diagnostics_window(diag,episode['onset_s'],end,job['pods'])))
            windows=[('full',0,duration),('initial_30',0,min(30,duration))]
            if duration>=120:windows += [('first_120',0,120),('last_120',duration-120,duration)]
            if duration>=300:windows += [('minute_'+str(t//60),t,min(duration,t+60)) for t in range(0,duration,60)]
            if phase=='main' and len(job['rates'])>1:
                windows += [('step_'+str(i),i*job['step'],min(duration,(i+1)*job['step'])) for i in range(len(job['rates']))]
            for name,start,end in windows:
                phases.append(dict(name=case.name,phase=phase,window=name,environment=job.get('environment','kubernetes'),
                    pods=job['pods'],pg_cpu=job['pg_cpu'],**http_window(http,start,end),**diagnostics_window(diag,start,end,job['pods'])))
            # Group adjacent observed renewal intervals. No interpolation over missing samples.
            renewals=[r for r in diag if 0<=r['seconds']<duration and (r.get('db_MaxLifetimeClosed_delta') or 0)>0]
            groups=[]
            for row in renewals:
                if not groups or row['seconds']-groups[-1][-1]['seconds']>15:groups.append([])
                groups[-1].append(row)
            for i,group in enumerate(groups):
                start=max(0,group[0]['seconds']-15);end=min(duration,group[-1]['seconds']+15)
                events.append(dict(name=case.name,phase=phase,event=i,first_observed_close_s=group[0]['seconds'],last_observed_close_s=group[-1]['seconds'],
                    observed_closes=sum(r['db_MaxLifetimeClosed_delta'] for r in group),**http_window(http,start,end),**diagnostics_window(diag,start,end,job['pods'])))
    output=BASE/'analysis';output.mkdir(exist_ok=True)
    csvsave(output/'mechanism-windows.csv',phases);csvsave(output/'renewal-events.csv',events);csvsave(output/'degradation-episodes.csv',episodes)
    (output/'mechanism-method.json').write_text(json.dumps(dict(
        descriptive_only=True,forecasting=False,causal_claim_from_event_association=False,
        windows='Half-open elapsed MONOTONIC intervals; HTTP binned by completion time; diagnostic counters assigned to the interval endpoint, without interpolation.',
        missing='Unknown values remain empty, with an explicit known-sample count. Missing diagnostic rows do not imply absence of an event.',
        gc='Observed GC maximum is the upper bucket since process start. New GC/scheduler maxima use per-process histogram increments between complete continuous samples; zero means no new events, empty means unknown. Bounds are not exact durations.',
        renewal='Adjacent nonzero observed MaxLifetimeClosed increments grouped when <=15s apart; descriptive window extends 15s on each side.',
        recovery='Constant-rate phases only. An episode starts with a measured p95>=200ms, HTTP error or scheduler drop. Recovery is retrospectively validated by 60 consecutive healthy seconds and >=95% scheduled/started/successful rate. Recovery time is onset to the start of that validated interval; it was not knowable in real time until the interval ended. Right-censored episodes remain unknown, not zero recovery time.',
        tcp='Target network namespace totals and probe namespace totals have different scope and must NOT be added; native namespaces overlap.',
        counts=dict(windows=len(phases),renewal_groups=len(events),episodes=len(episodes))),indent=2)+'\n')
    print(json.dumps(dict(mechanism_windows=len(phases),renewal_groups=len(events),episodes=len(episodes))))

if __name__=='__main__':main()
