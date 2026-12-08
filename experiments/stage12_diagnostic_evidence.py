"""Compact, coverage-labelled evidence for the requested component checks."""
import csv,json
from stage12_analyze import csvsave,read
from stage12_summarize import BASE


def main():
    with (BASE/'analysis/mechanism-windows.csv').open() as source:
        frames=[r for r in csv.DictReader(source) if r['window']=='full']
    fields={
        'pg_cores_median':'pg_cores_median',
        'pg_throttled_period_fraction_median':'pg_throttle_period_fraction_median',
        'pg_throttled_period_fraction_max':'pg_throttle_period_fraction_max',
        'api_throttled_period_fraction_median':'api_throttle_period_fraction_median',
        'api_throttled_period_fraction_max':'api_throttle_period_fraction_max',
        'pg_cpu_psi_max_pct':'pg_cpu_psi_some_avg10_max',
        'api_cpu_psi_max_pct':'api_cpu_psi_some_avg10_max',
        'host_cpu_psi_max_pct':'host_cpu_psi_some_avg10_max',
        'host_memory_psi_max_pct':'host_memory_psi_some_avg10_max',
        'host_io_psi_max_pct':'host_io_psi_some_avg10_max',
        'pg_memory_psi_max_pct':'pg_memory_psi_some_avg10_max',
        'api_memory_psi_max_pct':'api_memory_psi_some_avg10_max',
        'pg_io_psi_max_pct':'pg_io_psi_some_avg10_max',
        'api_io_psi_max_pct':'api_io_psi_some_avg10_max',
        'host_swap_used_max_kib':'host_swap_used_kb_max',
        'host_swap_in_pages_observed':'host_pswpin_delta_sum',
        'host_swap_out_pages_observed':'host_pswpout_delta_sum',
        'pg_swap_max_bytes':'pg_swap_bytes_max',
        'api_swap_max_bytes':'api_swap_bytes_max',
        'pg_oom_kill_counter_max':'pg_oom_kill_max',
        'api_oom_kill_counter_max':'api_oom_kill_max',
        'goroutines_all_api_max':'go_goroutines_max',
        'gomaxprocs_per_api_min_sample_median':'go_gomaxprocs_min_median',
        'gomaxprocs_per_api_max_sample_max':'go_gomaxprocs_max_max',
        'heap_live_per_api_max_bytes':'go_heap_live_bytes_per_api_max_max',
        'go_memory_limit_per_api_min_bytes':'go_memory_limit_bytes_per_api_min_median',
        'gc_limiter_ever_enabled_api_count_max':'go_gc_limiter_ever_enabled_api_count_max',
        'new_gc_pause_upper_bound_max_s':'go_gc_pause_new_max_bound_s_max',
        'new_gc_pause_known_intervals':'go_gc_pause_new_max_bound_s_known_samples',
        'scheduler_latency_upper_bound_max_s':'go_scheduler_latency_new_max_bound_s_max',
        'pg_lock_waiters_max':'pg_lock_wait_max',
        'pg_lwlock_waiters_max':'pg_lwlock_wait_max',
        'pg_blocked_max':'pg_blocked_max',
        'pg_deadlocks_observed':'pg_database_deadlocks_delta_sum',
        'pg_client_backends_max':'pg_backends_max',
        'api_active_requests_all_api_max':'api_active_requests_max',
        'pool_open_connections_max':'db_OpenConnections_max',
        'pool_connections_in_use_max':'db_InUse_max',
        'pool_wait_duration_rate_max_s_per_s':'db_wait_seconds_per_second_max',
        'pool_waits_observed':'db_WaitCount_delta_sum',
        'lifetime_closes_observed':'db_MaxLifetimeClosed_delta_sum',
        'tcp_target_retrans_observed':'tcp_retrans_delta_sum',
        'tcp_target_retrans_known_intervals':'tcp_retrans_delta_known_samples',
        'tcp_probe_retrans_observed':'probe_namespace_tcp_retrans_delta_sum',
        'tcp_target_listen_drops_observed':'tcp_ListenDrops_delta_sum',
        'tcp_target_timeouts_observed':'tcp_TCPTimeouts_delta_sum',
        'tcp_probe_listen_drops_observed':'probe_namespace_tcp_ListenDrops_delta_sum',
        'tcp_probe_timeouts_observed':'probe_namespace_tcp_TCPTimeouts_delta_sum',
        'tcp_rtt_samples_observed':'api_db_tcp_rtt_seconds_interval_count_sum',
        'tcp_rtt_collection_errors_observed':'api_db_tcp_rtt_errors_total_delta_sum',
        'sql_server_timing_samples_observed':'api_db_server_seconds_interval_count_sum',
        'sql_acquire_errors_observed':'api_db_acquire_errors_total_delta_sum',
        'sql_query_errors_observed':'api_db_query_errors_total_delta_sum',
        'pg_major_faults_observed':'pg_major_faults_delta_sum',
        'api_major_faults_observed':'api_major_faults_delta_sum',
        'collection_duration_max_s':'collection_seconds_max',
    }
    output=[]
    for frame in frames:
        job=read(BASE/frame['name']/'assignment.json')
        row={key:frame.get(key) for key in ('name','phase','environment','pods','pg_cpu','start','end',
            'diagnostic_samples','api_complete_samples','pg_valid_samples','known_seconds','slo_seconds','errors','dropped')}
        row['study']=job.get('study');row['warm']=job.get('warm')
        row['lifetime']=job.get('lifetime','5m')
        row.update({name:frame.get(source) for name,source in fields.items()})
        output.append(row)
    csvsave(BASE/'analysis/diagnostic-evidence.csv',output)
    mappings=[read(p) for p in sorted((BASE/'host-snapshots').glob('storage-map-*.json'))]
    page_sizes={int(v['results']['page_size']['stdout'].strip()) for v in mappings
        if v['results'].get('page_size',{}).get('returncode')==0}
    refaults=[]
    for path in sorted((BASE/'host-snapshots').glob('kindnet-delta-*.json')):
        value=read(path);row={k:v for k,v in value.items() if k!='memory_stat_deltas'}
        row.update(value['memory_stat_deltas']);row['source_assessment']=path.relative_to(BASE).as_posix()
        row['verified_page_size']=next(iter(page_sizes)) if len(page_sizes)==1 else None
        row['refault_bytes_delta']=row['workingset_refault_file']*row['verified_page_size'] if row['verified_page_size'] else None
        row['refault_bytes_equal_guest_read_bytes']=row['refault_bytes_delta']==row['read_bytes_delta'] if row['refault_bytes_delta'] is not None else None
        refaults.append(row)
    csvsave(BASE/'analysis/kindnet-refault-intervals.csv',refaults)
    process_memory=[]
    from stage12_analyze import flat
    for path in sorted((BASE/'host-snapshots').glob('kindnet-process-*.json')):
        value=read(path);results=value['results']
        status=flat(results.get('status',{}).get('stdout',''))
        smaps=flat(results.get('smaps_rollup',{}).get('stdout',''))
        io=flat(results.get('io',{}).get('stdout',''))
        row=dict(utc=value['utc'],source=path.relative_to(BASE).as_posix(),collection_seconds=value['elapsed_monotonic_s'],
                 **value['summary'])
        for key in ('VmRSS','RssAnon','RssFile','VmSwap'):row[key+'_kib']=status.get(key)
        row['threads']=status.get('Threads')
        for key in ('Rss','Pss','Pss_Anon','Pss_File','Pss_Shmem','Swap'):row['smaps_'+key+'_kib']=smaps.get(key)
        for key in ('rchar','wchar','read_bytes','write_bytes'):row['proc_io_'+key+'_cumulative']=io.get(key)
        row['executable']=results.get('executable_link',{}).get('stdout','').strip() or None
        process_memory.append(row)
    csvsave(BASE/'analysis/kindnet-process-memory.csv',process_memory)
    (BASE/'analysis/diagnostic-evidence-method.json').write_text(json.dumps(dict(
        field_sources=fields,rows=len(output),
        kindnet_process_memory='Read-only /proc process snapshots. Kernel kB labels are reported as KiB. Process RSS/PSS is not total cgroup file cache or memory.current. proc_io fields are lifetime cumulative counters, not bytes read during one trial; do not infer a rate from one snapshot. Collection occurs during the stated live experiment and is not atomic.',
        source='mechanism-windows.csv, full interval of each measured phase; no new model or interpolation',
        interpretation='Empty values are unknown, not zero. Diagnostic sample coverage accompanies every row. Counter sums cover only known continuous intervals and need not equal full-run totals. PSI maxima are sampled avg10 values. API metrics may aggregate many processes; heap and Go limit fields explicitly refer to one API. GC and scheduler maxima are histogram upper bounds. InUse and WaitDuration rate are not instantaneous queue length. Target/probe TCP namespaces may overlap and must not be added. Native Linux remains WSL2. HTTP window totals use completion-time bins; scheduled-cohort totals remain in case-summary.csv.'
    ),indent=2)+'\n')
    print(json.dumps(dict(diagnostic_evidence_rows=len(output),kindnet_refault_intervals=len(refaults))))


if __name__=='__main__':main()
