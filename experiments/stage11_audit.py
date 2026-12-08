"""Read-only retrospective audit of stage 10; writes only a new stage11 directory."""
import csv, hashlib, json, statistics as st
from pathlib import Path
from stage10_analysis import rows, read
from stage10_scoring import prediction_score
ROOT=Path(__file__).resolve().parents[1]
OLD=ROOT/'experiments/results/live-20261205-101613'
OUT=ROOT/'experiments/results/stage11-stage10-audit'
def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def csvsave(p,data):
    with p.open('w',newline='',encoding='utf8') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in data for k in r)));w.writeheader();w.writerows(data)
def main():
    OUT.mkdir(exist_ok=True)
    seal=OUT/'stage10-seal.json'
    files=[p for p in OLD.rglob('*') if p.is_file()]+[ROOT/'STAGE10_REPORT.md']
    hashes={p.relative_to(ROOT).as_posix():sha(p) for p in files}
    if seal.exists(): assert hashes==read(seal),'stage10 changed since seal'
    else: seal.write_text(json.dumps(hashes,indent=2)+'\n')
    assert sha(ROOT/'STAGE10_REPORT.md')==read(OLD/'final-audit.json')['report_sha256']
    plan=read(OLD/'stage10-plan.json'); events=[]; onsets=[]; features=[];occupancy=[]
    for name in read(OLD/'completed.json'):
        p=OLD/name;a=read(p/'assignment.json');fs=rows(p/'measurements.jsonl');es=rows(p/'interventions.jsonl')
        for e in es:
            if e['event']=='apply':
                events.append(dict(run=name,**a,pulse=e['pulse'],nominal_ms=e['amplitude_ms'],actual_ms=e['amplitude_ms'] if a['scenario']!='control' else 0,
                                   started=e['started'],all_applied=e['applied'],application_span_seconds=e['applied']-e['started'],command_form='step'))
        if a['split']!='test':continue
        for e in es:
            if e['event']!='apply':continue
            removal=next(x for x in es if x['event']=='remove' and x['pulse']==e['pulse'])
            start=(e['applied']+removal['started'])/2
            stable=[f for f in fs if f['reliable'] and start<=f['t']-f['seconds'] and f['t']<=removal['started']]
            if stable:
                occupancy.append(dict(run=name,scenario=a['scenario'],amplitude_ms=e['amplitude_ms'],windows=len(stable),
                    arrival_rps=st.median(f['requests']/f['seconds'] for f in stable),
                    roundtrip_ms=st.median(f['values']['roundtrip_ms'] for f in stable),
                    service_occupancy_proxy=st.median(f['requests']/f['seconds']*f['values']['roundtrip_ms']/(1000*plan['pods']*plan['max_open']) for f in stable),
                    acquire_ms=st.median(f['values']['acquire_ms'] for f in stable),pg_cpu_cores=st.median(f['pg_cpu_cores'] for f in stable),
                    note='lambda times mean connection service time divided by total pool slots; excludes leased pool holders, not a measured saturation boundary'))
        scores,truth=prediction_score(p,plan)
        baseline=fs[:5]; base={k:st.median(f['values'][k] for f in baseline) for k in fs[0]['values']}
        active=False; count=0
        for i,w in enumerate(truth):
            count=count+1 if w['scorable'] and w['degraded'] else 0
            if count>=2 and not active:
                start=truth[i-1]['start'];applies=[e for e in es if e['event']=='apply' and e['started']<=w['t']]
                event=applies[-1] if applies else None
                eligible=[f for f in fs if start-30<=f['t']<=start-10 and f['reliable']]
                after=[f for f in fs if event and event['applied']<f['t']<=start-10 and f['reliable']]
                onsets.append(dict(run=name,scenario=a['scenario'],onset=start,confirmed=w['t'],pulse=event['pulse'] if event else None,
                    amplitude_ms=event['amplitude_ms'] if event else None,
                    onset_minus_apply_start=start-event['started'] if event else None,onset_minus_all_applied=start-event['applied'] if event else None,
                    available_10_30s_windows=len(eligible),post_apply_windows_with_10s_lead=len(after)))
                for f in eligible:
                    features.append(dict(run=name,scenario=a['scenario'],onset=start,lead_seconds=start-f['t'],
                        **{k:f['values'][k]-base[k] for k in base},
                        after_apply=bool(event and f['t']>event['applied'])))
                active=True
            if not count:active=False
    csvsave(OUT/'intervention-shapes.csv',events);csvsave(OUT/'slo-onsets.csv',onsets);csvsave(OUT/'pre-onset-residuals.csv',features)
    csvsave(OUT/'steady-service-occupancy.csv',occupancy)
    result=dict(stage10_unchanged=True,sealed_files=len(hashes),test_onsets=len(onsets),
        onsets_with_post_apply_10s_windows=sum(r['post_apply_windows_with_10s_lead']>0 for r in onsets),
        application_span_median=st.median(r['application_span_seconds'] for r in events if r['actual_ms']),
        application_span_max=max(r['application_span_seconds'] for r in events if r['actual_ms']),
        negative_result=read(OLD/'analysis/summary.json')['prediction'],
        interpretation='Retrospective audit; step commands are not instantaneous across Pods. Absence of 10s post-forcing observations does not prove all possible precursors absent. No algorithm tuning on stage10 test outcomes.')
    (OUT/'summary.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
if __name__=='__main__':main()
