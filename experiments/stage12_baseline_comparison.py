"""Match the original Stage11 pre-pulse interval and health thresholds exactly."""
import csv,json,statistics
from stage12_analyze import read,csvsave,http_window
from stage12_summarize import BASE
from stage12_status import ready
out=[]
for path in sorted(BASE.glob('*/analysis/http-1s.csv')):
    case=path.parent.parent
    if not ready(case):continue
    job=read(case/'assignment.json')
    if job['duration']<30:continue
    with path.open() as f:h=[{k:float(v) if v else None for k,v in r.items()} for r in csv.DictReader(f)]
    window=http_window(h,12,30);rate=job['pods']*job['rates'][0]
    ratio=sum(r['success'] for r in h if 12<=r['second']<30)/(18*rate)
    healthy=window['known_seconds']==18 and window['slo_seconds']==0 and window['error_fraction'] is not None and window['error_fraction']<=.01 and ratio>=.95
    out.append(dict(name=case.name,study=job.get('study'),environment=job.get('environment','kubernetes'),warm=job['warm'],pg_cpu=job['pg_cpu'],pods=job['pods'],configured_rps=rate,
        legacy_sampler=job.get('legacy_sampler',False),healthy_baseline=healthy,successful_to_offered_ratio=ratio,**window))
csvsave(BASE/'analysis/stage11-window-comparison.csv',out)
groups=[]
for warm in ('pool_only','sql_all'):
    a=[r for r in out if r['study']=='warm_confirmation' and r['warm']==warm]
    if a:groups.append(dict(warm=warm,cases=len(a),healthy=sum(r['healthy_baseline'] for r in a),
        median_error_fraction=statistics.median(r['error_fraction'] for r in a),median_slo_seconds=statistics.median(r['slo_seconds'] for r in a)))
result=dict(window='[12,30), the original Stage11 definition: all 18 p95<200ms, errors<=1%, successful/offered>=95%',groups=groups)
(BASE/'analysis/stage11-window-comparison.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
