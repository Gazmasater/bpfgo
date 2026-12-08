"""Read existing sealed HTTP CSVs to distinguish failed health criteria from missing observations."""
import csv,json,statistics
from pathlib import Path
from stage12_analyze import csvsave,read
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
OLD=ROOT/'experiments/results/live-20261205-212503'
audit=read(BASE/'stage11-baseline-audit.json');out=[]
for prior in audit:
    case=OLD/prior['run'];job=read(case/'assignment.json')
    with (OLD/'analysis'/(case.name+'-http.csv')).open() as f:
        rows=[r for r in csv.DictReader(f) if 12<=float(r['start']) and float(r['end'])<=30]
    values=[float(r['p95_ms']) for r in rows if r['p95_ms']]
    n=sum(int(r['count']) for r in rows);errors=sum(int(r['errors']) for r in rows)
    ratio=sum(int(r['ok']) for r in rows)/(18*job['base_rps'])
    bad=sum(v>=200 for v in values);er=errors/n if n else None
    healthy=len(rows)==18 and len(values)==18 and bad==0 and er<=.01 and ratio>=.95
    out.append(dict(**prior,base_rps=job['base_rps'],http_known_seconds=len(values),http_slo_seconds=bad,
        http_errors=errors,http_completed=n,http_error_fraction=er,http_success_to_offered_ratio=ratio,
        median_1s_p95_ms=statistics.median(values) if values else None,healthy_baseline=healthy,
        failed_latency=bad>0,failed_errors=er is not None and er>.01,failed_throughput=ratio<.95,
        missing_http=len(values)<18))
csvsave(BASE/'stage11-baseline-causes.csv',out)
summary=dict(cases=len(out),healthy=sum(r['healthy_baseline'] for r in out),
    **{k:sum(r[k] for r in out) for k in ('failed_latency','failed_errors','failed_throughput','missing_http')},
    counts_overlap=True,definition='Original Stage11 criterion, first pre-pulse interval [12,30): all 18 p95<200ms, errors<=1%, successful completions/offered>=95%. Existing HTTP CSVs are read only.',
    by_fraction=[dict(fraction=f,cases=len(a),slo_seconds_min=min(x['http_slo_seconds'] for x in a),slo_seconds_max=max(x['http_slo_seconds'] for x in a),error_fraction_median=statistics.median(x['http_error_fraction'] for x in a)) for f in (.5,.7,.8,.9,.95) if (a:=[x for x in out if x['fraction']==f])])
(BASE/'stage11-baseline-causes.json').write_text(json.dumps(summary,indent=2)+'\n');print(json.dumps(summary))
