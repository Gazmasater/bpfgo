"""Run-level summaries; shared-host runs are not presumed statistically independent."""
import collections,csv,json,math,statistics
from stage12_analyze import read,csvsave
from stage12_summarize import BASE,rate_verified_window

def wilson(successes,n):
    if not n:return None,None
    z=1.959963984540054;p=successes/n;den=1+z*z/n
    center=(p+z*z/(2*n))/den;radius=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
    return center-radius,center+radius

def main():
    cases=read(BASE/'analysis/summary.json')['cases']
    with (BASE/'analysis/stage11-window-comparison.csv').open() as f:
        baselines={r['name']:r for r in csv.DictReader(f)}
    grouped=collections.defaultdict(list);run_health=[];pending_schema=[]
    keys=('study','environment','pods','pg_cpu','warm','duration','configured_total_rps','load_axis','lifetime','legacy_sampler','liveness','helper_log_driver')
    for case in cases:
        required=('full_known_seconds','full_slo_seconds','cohort_errors','cohort_dropped','cohort_success_rps')
        missing=[key for key in required if key not in case]
        if missing:
            pending_schema.append(dict(name=case['name'],missing=missing));continue
        job=read(BASE/case['name']/'assignment.json')
        row={key:case.get(key,job.get(key)) for key in keys}
        row['lifetime']=job.get('lifetime','5m');row['liveness']=job.get('liveness',True) if row['environment']=='kubernetes' else None
        row['legacy_sampler']=job.get('legacy_sampler',False);row['helper_log_driver']=job.get('helper_log_driver','json-file') if row['environment']!='linux' else 'native_stdout'
        grouped[tuple(row.items())].append(case)
        rate=case.get('configured_total_rps')
        window=rate_verified_window(BASE/case['name']/'analysis/http-1s.csv',rate,job['duration']) if rate else None
        state_ok=case['state_evidence_complete'] and case['restarts']==0 and case['identity_changed'] is False and case['all_running']
        run_health.append(dict(name=case['name'],**row,original_baseline_healthy=baselines.get(case['name'],{}).get('healthy_baseline'),
            validated_60s_window_available=window is not None,validated_60s_window=json.dumps(window),
            no_restart_verified_whole_run=state_ok,validated_60s_with_no_restart_whole_run=window is not None and state_ok,
            all_seconds_healthy=case['full_known_seconds']==job['duration'] and case['full_slo_seconds']==0 and case['cohort_errors']==0 and case['cohort_dropped']==0 and rate is not None and case['cohort_success_rps']>=.95*rate and state_ok))
    summaries=[]
    health={r['name']:r for r in run_health}
    for key,group in grouped.items():
        row=dict(key);row['runs']=len(group);row['names']=json.dumps([r['name'] for r in group])
        for field in ('cohort_error_fraction','cohort_success_rps','full_slo_seconds','pg_cores_median',
                      'pg_throttle_period_fraction_median','host_psi_memory_max','host_psi_io_max','go_goroutines_max'):
            values=[c[field] for c in group if c.get(field) is not None]
            row[field+'_known_runs']=len(values)
            for label,fn in (('median',statistics.median),('min',min),('max',max)):
                row[field+'_'+label]=fn(values) if values else None
        for field in ('validated_60s_with_no_restart_whole_run','all_seconds_healthy'):
            successes=sum(bool(health[c['name']][field]) for c in group)
            low,high=wilson(successes,len(group))
            row[field+'_runs']=successes;row[field+'_wilson95_low']=low;row[field+'_wilson95_high']=high
        summaries.append(row)
    csvsave(BASE/'analysis/study-summary.csv',summaries);csvsave(BASE/'analysis/run-health.csv',run_health)
    (BASE/'analysis/study-summary-method.json').write_text(json.dumps(dict(
        pending_uniform_reanalysis=pending_schema,
        aggregation='Run is the unit of replication. Report median and min/max across runs; no pooling of autocorrelated HTTP requests as independent scientific replicates. Old pilot summaries missing required schema are explicitly listed pending uniform reanalysis; not interpreted as successful or failed health.',
        uncertainty='Wilson 95% intervals are descriptive binomial intervals conditional on independent comparable runs; a shared host and sequential experiments can violate independence. They do not establish deployment reliability. Single-run intervals are necessarily broad.',
        health='Original Stage11 baseline [12,30) is retained separately. A verified 60s window requires p95<200ms, zero errors/drops, and >=95% scheduled/started/successful rate, plus unchanged process identity and zero recorded restarts over the whole run. All-seconds healthy additionally requires every second observed/healthy and the entire scheduled HTTP cohort without errors/drops. Failed final state cannot count as restart-free.'),indent=2)+'\n')
    print(json.dumps(dict(groups=len(summaries),run_health_records=len(run_health),pending_uniform_reanalysis=pending_schema)))

if __name__=='__main__':main()
