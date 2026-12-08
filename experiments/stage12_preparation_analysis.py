"""Audit actual warm-up timings and acknowledgements instead of assuming equivalence."""
import json,statistics
from stage12_analyze import read,rows,csvsave
from stage12_summarize import BASE
from stage12_status import verified_preparation_failure

def main():
    out=[]
    for path in sorted(BASE.glob('*/assignment.json')):
        case=path.parent;job=read(path)
        if not (case/'cleanup.json').exists():continue
        events=list(rows(case/'events.jsonl'))
        if verified_preparation_failure(case):
            out.append(dict(name=case.name,phase='preparation_failed_before_light_warm',environment=job.get('environment','kubernetes'),
                pods=job['pods'],assigned_warm=job['warm'],main_observation_available=False,
                reason=read(case/'preparation-failure-assessment.json')['reason']))
        for label in ('sql-warm','recovery-sql-warm'):
            record=case/(label+'.json')
            if not record.exists():continue
            acks=read(record);points=[]
            for ack in acks:points.extend([(ack['started'],1),(ack['completed'],-1)])
            running=peak=0
            for stamp,change in sorted(points):running+=change;peak=max(peak,running)
            durations=[a['completed']-a['started'] for a in acks]
            verified=len(acks)==job['pods'] and all(a.get('body',{}).get('warmed')==4 and a.get('body',{}).get('queries_per_connection')==6 for a in acks)
            out.append(dict(name=case.name,phase=label,environment=job.get('environment','kubernetes'),pods=job['pods'],
                api_acknowledgements=len(acks),all_expected_api_acks_verified=verified,max_concurrent_api_warm_calls=peak,
                elapsed_s=max(a['completed'] for a in acks)-min(a['started'] for a in acks) if acks else None,
                per_api_seconds_min=min(durations) if durations else None,per_api_seconds_max=max(durations) if durations else None,
                per_api_seconds_median=statistics.median(durations) if durations else None,
                verified_sql_queries=len(acks)*4*6 if verified else None))
        starts=[e for e in events if e['event']=='sham_warm_wait_started'];ends=[e for e in events if e['event']=='sham_warm_wait_finished']
        if starts and ends:out.append(dict(name=case.name,phase='sham_wait',environment=job.get('environment','kubernetes'),
            pods=job['pods'],elapsed_s=ends[0]['t']-starts[0]['t'],configured_wait_s=job['warm_wait_seconds']))
    csvsave(BASE/'analysis/preparation-timings.csv',out)
    (BASE/'analysis/preparation-method.json').write_text(json.dumps(dict(
        method='Use recorded MONOTONIC start/end acknowledgements. Sweep interval endpoints to count concurrent API warm calls. Each verified response must confirm four held connections and six queries per connection.',
        correction='All three environments perform SQL warm sequentially across API processes. The eight-worker control helper is for opening/releasing pools, not for SQL warm. A previous working note incorrectly called Docker/Kubernetes SQL warm parallel. Native SQL warm uses direct urllib HTTP; Docker/Kubernetes use docker exec curl, so transport overhead differs.',
        old_preparation='Stage9.configure, inherited by Stage11, also sent 2 RPS per API for 3s followed by 12s quiet. Neither that light warm-up nor opening all connections guarantees that every connection has executed the SQL. The separate Stage12 sql_all intervention does.',
        sham='The 3.4-second sham duration was fixed from the original five SQL-warm timings before the new sham measurements. It is not retrospectively adjusted to each later warm duration. Compare observed durations in this CSV.'),indent=2)+'\n')
    print(json.dumps(dict(rows=len(out),verified_sql_warms=sum(r.get('all_expected_api_acks_verified') is True for r in out),
        observed_max_concurrency=max((r.get('max_concurrent_api_warm_calls',0) for r in out),default=None))))

if __name__=='__main__':main()
