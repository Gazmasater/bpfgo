"""Descriptive matched-process-age comparison, not a proof of bistability."""
import json,statistics
from stage12_summarize import BASE
from stage12_status import ready
from stage12_analyze import read,http_window,csvsave
from stage12_mechanisms import numeric_rows,diagnostics_window

def age_origin(diag):
    offsets=[r['api_process_age_approx_median_s']-r['seconds'] for r in diag
             if r.get('api_process_age_approx_median_s') is not None and r['seconds']>=0]
    if not offsets:return dict(offset_s=None,offset_span_s=None,stable=False)
    span=max(offsets)-min(offsets)
    return dict(offset_s=statistics.median(offsets),offset_span_s=span,stable=span<2)

def main():
    control=BASE/'post-maintenance-kubernetes-default-1800'
    assert ready(control),'A contemporary measured reference is required'
    reference_diag=numeric_rows(control/'analysis/diagnostics.csv');reference_http=numeric_rows(control/'analysis/http-1s.csv')
    reference_age=age_origin(reference_diag);reference_duration=read(control/'assignment.json')['duration']
    clock_offset=read(BASE/'analysis/host-analysis-method.json').get('boottime_monotonic_offset_abs_max_s')
    clocks_compatible=clock_offset is not None and clock_offset<.1
    rows=[]
    for case in sorted(BASE.iterdir()):
        if not case.is_dir() or not (case/'assignment.json').exists() or not ready(case):continue
        job=read(case/'assignment.json')
        if job.get('study')!='hysteresis_recovery':continue
        for phase,windows in [('main',[('before_overload',0,120),('after_overload',240,360)]),('recovery',[('after_reset',0,120)])]:
            folder=case/('analysis' if phase=='main' else 'analysis-recovery')
            if not (folder/'http-1s.csv').exists():
                rows.append(dict(case=case.name,phase=phase,comparison='after_reset',role='history',source_case=case.name,
                    age_match_available=False,reason='Recovery validation unavailable; consult the recorded protocol or technical failure. Absence of HTTP data is not health.'))
                continue
            h=numeric_rows(folder/'http-1s.csv');d=numeric_rows(folder/'diagnostics.csv');age=age_origin(d)
            for label,start,end in windows:
                rows.append(dict(case=case.name,phase=phase,comparison=label,role='history',source_case=case.name,
                    **age,**http_window(h,start,end),**diagnostics_window(d,start,end,job['pods'])))
                valid=clocks_compatible and age['stable'] and reference_age['stable']
                a=start+age['offset_s']-reference_age['offset_s'] if valid else None
                b=end+age['offset_s']-reference_age['offset_s'] if valid else None
                valid=valid and a>=0 and b<=reference_duration
                row=dict(case=case.name,phase=phase,comparison=label,role='constant_load_reference',source_case=control.name,
                         age_match_available=valid,**reference_age)
                if valid:row.update(http_window(reference_http,a,b),**diagnostics_window(reference_diag,a,b,job['pods']))
                rows.append(row)
    csvsave(BASE/'analysis/history-age-comparison.csv',rows)
    (BASE/'analysis/history-comparison-method.json').write_text(json.dumps(dict(
        method='Match windows by median API process age estimated from /proc stat startticks and MONOTONIC. Offset must vary by <2 seconds in each phase; this is a continuity diagnostic, not precision of connection age. No interpolation of HTTP or diagnostics. Half-open comparison boundaries may be fractional seconds; rows selected by their bin timestamps.',
        reference=control.name,reference_runs=1,history_repeats=5,
        boottime_monotonic_offset_abs_max_s=clock_offset,clocks_compatible=clocks_compatible,
        limits='The same single reference is reused across five histories; these are not five independent reference replicates. Matching API process age does not match each connection age, previous PG restarts or shared host state. Different outcomes after overload describe history dependence, not thermodynamic hysteresis or bistability. Automatic restarts are separately reported in recovery-validation.csv.'),indent=2)+'\n')
    print(json.dumps(dict(history_comparison_rows=len(rows))))

if __name__=='__main__':main()
