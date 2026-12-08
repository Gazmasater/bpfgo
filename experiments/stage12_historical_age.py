"""Read-only bounds on connection age in the original 25 pre-pulse intervals."""
import json,statistics
from stage12_analyze import read,rows,csvsave,utc
from stage12_summarize import ROOT,BASE
OLD=ROOT/'experiments/results/live-20261205-212503'
out=[]
for prior in read(BASE/'stage11-baseline-audit.json'):
    case=OLD/prior['run'];anchor=read(case/'clock-anchor-baseline.json');pool=read(case/'pool-prewarm.json')
    first=next(rows(case/'requests.jsonl'))
    origin=utc(first['started_utc'])-first['started_elapsed_seconds']
    value=read(case/'pods-before.json');pods=value['items'] if isinstance(value,dict) else value
    starts=[utc(c['state']['running']['startedAt']) for p in pods for c in p['status']['containerStatuses'] if 'running' in c['state']]
    pg=read(case/'postgres-before.json');pgstarts=[utc(c['state']['running']['startedAt']) for c in pg['status']['containerStatuses'] if 'running' in c['state']]
    out.append(dict(run=case.name,load_origin_utc=origin,api_processes_known=len(starts),
        oldest_api_age_at_baseline_end_utc_s=origin+30-min(starts) if starts else None,
        youngest_api_age_at_baseline_start_utc_s=origin+12-max(starts) if starts else None,
        pg_process_age_at_baseline_end_utc_s=origin+30-min(pgstarts) if pgstarts else None,
        pool_opening_to_load_start_monotonic_s=anchor['origin']-pool['started'],
        pool_opening_completion_to_load_start_monotonic_s=anchor['origin']-pool['completed'],
        pool_preparation_monotonic_s=pool['completed']-pool['started'],
        api_restarts_before_load=sum(c['restartCount'] for p in pods for c in p['status']['containerStatuses'])))
csvsave(BASE/'stage11-setup-age.csv',out)
result=dict(cases=len(out),all_30_api_process_starts_known=all(v['api_processes_known']==30 for v in out),
    oldest_api_age_at_baseline_end_utc_max_s=max(v['oldest_api_age_at_baseline_end_utc_s'] for v in out),
    pool_opening_to_load_start_monotonic_max_s=max(v['pool_opening_to_load_start_monotonic_s'] for v in out),
    note='An API connection cannot be older than its process. API age uses UTC and is an approximate bound subject to the recorded clock caveat; pool preparation uses the original MONOTONIC anchor. No original file is modified.',rows=out)
(BASE/'stage11-setup-age.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({k:v for k,v in result.items() if k!='rows'}))
