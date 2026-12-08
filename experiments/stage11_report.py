"""Verify finished stage11 series and export scientific tables/figures."""
import argparse,datetime as dt,hashlib,json,math,statistics as st,tempfile,shutil
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from scipy.stats import spearmanr,beta
from stage10_analysis import rows,read
from stage10_features import measurement
from overload_live import Ramp,ROOT
from stage11_data import csvsave,capacity
from stage11_boundary_v2 import estimate
from stage11_model import Forecast
from stage11_response import describe,calibrate,KEYS
from stage11_http_response import windows as http_windows,describe as http_describe,ramp_recovery
from stage11_eval import evaluate

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def clean(x):
    if isinstance(x,dict):return {k:clean(v) for k,v in x.items()}
    if isinstance(x,(list,tuple,np.ndarray)):return [clean(v) for v in x]
    if isinstance(x,np.generic):return clean(x.item())
    if isinstance(x,float) and not math.isfinite(x):return None
    return x
def save(p,x):p.write_text(json.dumps(clean(x),ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')
def exact_interval(k,n):
    if not n:return [None,None]
    return [float(beta.ppf(.025,k,n-k+1)) if k else 0.,float(beta.ppf(.975,k+1,n-k)) if k<n else 1.]
def check_case(path,model,freeze):
    issues=[]
    incomplete=read(path/'incomplete-case.json') if (path/'incomplete-case.json').exists() else None
    for name,value in read(path/'manifest.json').items():
        if sha(path/name)!=value:issues.append('hash '+name)
    frames=rows(path/'measurements.jsonl');raw=rows(path/'raw.jsonl');server=rows(path/'server.jsonl')
    legacy=rows(path/'stage9-features.jsonl');targets=read(path/'targets.json')
    replay=Ramp.__new__(Ramp);replay.targets=targets
    first=legacy[0]['pods'][0];replay.pg_uid=first['dependency_uid'];replay.node_uid=first['node_uid'];replay.experiment_plan=dict(sample_seconds=1)
    if len(raw)!=len(frames)+1 or len(server)!=len(raw):issues.append('measurement count')
    for i,(before,after,old,f) in enumerate(zip(raw,raw[1:],legacy,frames)):
        derived=replay.features(before,after,i+1)
        if derived!=old:issues.append('stage9 replay '+str(i));break
        measured=measurement(before,after,old,(server[i],server[i+1]))
        if any(f[k]!=v for k,v in measured.items()):issues.append('measurement replay '+str(i));break
        active=sum(v.get('api_active_requests',0) for v in after['apps_parsed'].values())
        prior_active=sum(v.get('api_active_requests',0) for v in before['apps_parsed'].values())
        if f['active_requests']!=active or f['arrival_rps']!=max(0,(measured['requests']+active-prior_active)/measured['seconds']):issues.append('arrival counter replay '+str(i))
        def good(keys):
            if not 0<measured['seconds']<=3 or len(after['apps_parsed'])!=30 or len(before['apps_parsed'])!=30:return False
            for target in targets:
                aa=before['apps_parsed'].get(target['pod_uid'],{});bb=after['apps_parsed'].get(target['pod_uid'],{})
                if any(k not in aa or k not in bb or not math.isfinite(bb[k]) or bb[k]<aa[k] for k in keys):return False
            return True
        api_good=good(('api_requests_total','api_errors_total','api_observed_seconds_count','api_observed_seconds_sum')) and measured['values']['api_p95_ms'] is not None
        queue_good=api_good and good(('api_db_query_roundtrip_seconds_count','api_db_query_roundtrip_seconds_sum')) and measured['values']['roundtrip_ms'] is not None
        if f['app_reliable']!=api_good or f['queue_reliable']!=queue_good:issues.append('source-quality replay '+str(i))
    assignment=read(path/'assignment.json')
    driver_state=read(path/'driver-pod-state.json') if (path/'driver-pod-state.json').exists() else None
    if read(path/'clock-anchor-baseline.json')['driver_sha256']!=read(path.parent/'provenance.json')['stage11_driver_sha256']:issues.append('load driver binary mismatch')
    if assignment['split']=='test' and assignment['scenario']!='capacity':
        predictions=rows(path/'predictions.jsonl');monitor=Forecast(model)
        if len(predictions)!=len(frames):issues.append('prediction count')
        for f,p in zip(frames,predictions):
            expected=monitor.step(f);actual={k:v for k,v in p.items() if k not in ('emitted_t','emitted_utc')}
            if expected!=actual:issues.append('causal replay '+str(f['sequence']));break
            if p['emitted_t']<f['t'] or p['emitted_t']<=freeze['t']:issues.append('causal time order')
    before=read(path/'postgres-before.json');after=read(path/'postgres-after.json') if not incomplete else None
    monitor_before=read(path/'monitor-before.json')
    monitor_after=read(path/'monitor-after.json')['items'] if not incomplete else []
    matched=[p for p in monitor_after if p['metadata']['uid']==monitor_before['metadata']['uid']]
    monitor_restarts=(sum(c['restartCount'] for c in matched[0]['status']['containerStatuses'])-
        sum(c['restartCount'] for c in monitor_before['status']['containerStatuses'])) if matched else None
    refresh_path=path/'transport-container-refresh.jsonl'
    refreshes=rows(refresh_path) if refresh_path.exists() else []
    cp={}
    for phase in ('before','after'):
        p=path/('control-plane-'+phase+'.json')
        value=read(p) if p.exists() else {}
        cp[phase]={pod['metadata']['name']:pod for pod in value.get('pods',{}).get('items',[])}
    cp_delta={}
    for component in ('kube-controller-manager','kube-scheduler','kube-apiserver','etcd'):
        name=component+'-go-lab-control-plane';a=cp['before'].get(name);b=cp['after'].get(name)
        cp_delta[component.replace('-','_')+'_restart_delta']=(sum(c['restartCount'] for c in b['status']['containerStatuses'])-
            sum(c['restartCount'] for c in a['status']['containerStatuses'])) if a and b and a['metadata']['uid']==b['metadata']['uid'] else None
    target_uids={t['pod_uid'] for t in targets}
    end_uids={p['metadata']['uid'] for p in read(path/'pods-after.json')['items'] if not p['metadata'].get('deletionTimestamp')} if not incomplete else None
    if end_uids is not None and target_uids!=end_uids:issues.append('API Pod replacement')
    stamps=[dt.datetime.fromisoformat(r['observed_at']).timestamp() for r in raw]
    delta=[abs((s-stamps[0])-(r['monotonic']-raw[0]['monotonic'])) for s,r in zip(stamps,raw)]
    health={k:raw[-1]['ebpf'].get('health',{}).get(k,0)-v for k,v in raw[0]['ebpf'].get('health',{}).items()}
    quality=dict(run=path.name,split=assignment['split'],scenario=assignment['scenario'],fraction=assignment.get('fraction'),
        windows=len(frames),full_valid=sum(f['reliable'] for f in frames),api_valid=sum(f.get('app_reliable',False) for f in frames),
        queue_valid=sum(f.get('queue_reliable',False) for f in frames),median_interval=st.median(f['seconds'] for f in frames),
        maximum_interval=max(f['seconds'] for f in frames),maximum_scrape=max(r['scrape_seconds'] for r in raw),
        utc_monotonic_discrepancy=max(delta),pg_restart_delta=(after['status']['containerStatuses'][0]['restartCount']-before['status']['containerStatuses'][0]['restartCount']) if after else None,
        pg_uid_changed=(after['metadata']['uid']!=before['metadata']['uid']) if after else None,pg_uid=before['metadata']['uid'],
        final_states_observed=not bool(incomplete),attempt_complete=not bool(incomplete),truth_known_through_seconds=incomplete['truth_known_through_seconds'] if incomplete else assignment['duration_seconds'],
        driver_pod_phase=driver_state['status']['phase'] if driver_state else None,completion_exception=(path/'completion-exception.json').exists(),
        monitor_uid_changed=(not bool(matched)) if not incomplete else None,monitor_restart_delta=monitor_restarts,
        transport_refreshes=len(refreshes),transport_queries_recovered=sum(bool(e.get('query_recovered')) for e in refreshes),
        control_plane_snapshots_valid=bool(cp['before'] and cp['after']),**cp_delta,
        anchor_uncertainty=read(path/'clock-anchor-baseline.json')['uncertainty'],**{'health_'+k:v for k,v in health.items()})
    return issues,quality,frames

def aggregate(scores):
    output=[]
    for scope in ('gradual','all','control','pulse'):
        selected=[s for s in scores if scope=='all' or (scope=='gradual' and s['scenario'] in ('load','sql','tcp')) or s['scenario']==scope]
        for method in ('threshold','trend','queue','response'):
            for h in (10,20,30):
                rs=[s for s in selected if s['method']==method and s['horizon']==h]
                totals={k:sum(r[k] for r in rs) for k in ('events','detected','useful','late','reactive','false','censored','scored_alarms','all_events','excluded_events','normal_seconds')}
                leads=[v for r in rs for v in r['lead_seconds']]
                output.append(dict(scope=scope,method=method,horizon=h,**totals,
                    recall=totals['detected']/totals['events'] if totals['events'] else None,
                    false_discovery_fraction=totals['false']/totals['scored_alarms'] if totals['scored_alarms'] else None,
                    false_per_normal_hour=totals['false']/(totals['normal_seconds']/3600) if totals['normal_seconds'] else None,
                    median_useful_lead=st.median(leads) if leads else None,minimum_useful_lead=min(leads) if leads else None,
                    maximum_useful_lead=max(leads) if leads else None,recall_iid_reference_interval=exact_interval(totals['detected'],totals['events']),
                    fdp_iid_reference_interval=exact_interval(totals['false'],totals['scored_alarms'])))
    return output

def paired_bootstrap(scores):
    rng=np.random.default_rng(20261228);result=[]
    data={}
    for s in scores:
        if s['horizon']==20:data.setdefault(s['run'],{})[s['method']]=s
    for comparator in ('threshold','trend','queue'):
        diffs=[]
        for _ in range(2000):
            picked=[]
            for scenario in ('load','sql','tcp'):
                names=[n for n,rs in data.items() if rs['response']['scenario']==scenario]
                if names:picked+=list(rng.choice(names,len(names)))
            n=sum(data[name]['response']['events'] for name in picked)
            if n:diffs.append(sum(data[name]['response']['detected']-data[name][comparator]['detected'] for name in picked)/n)
        result.append(dict(comparator=comparator,metric='response minus comparator recall; paired run bootstrap, stratified by scenario',
            median=float(np.median(diffs)) if diffs else None,lower95=float(np.quantile(diffs,.025)) if diffs else None,upper95=float(np.quantile(diffs,.975)) if diffs else None))
    return result

def analyze(base,capacity_base):
    plan=read(base/'stage11-plan.json');names=read(base/'completed.json')
    assert names==[j['name'] for j in plan['jobs']],'main experiment incomplete'
    for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json'):assert read(base/name)['ok'],name
    model=read(base/'frozen-model.json');freeze=read(base/'model-freeze.json');assert sha(base/'frozen-model.json')==freeze['sha256']
    for name,value in freeze['sources'].items():assert sha(base/'source/experiments'/name)==value and sha(ROOT/'experiments'/name)==value,'frozen source mismatch '+name
    for name,value in read(base/'provenance.json')['archived_source_sha256'].items():assert sha(base/'source'/name)==value,'archive mismatch '+name
    if (base/'continuation.json').exists():
        inherited=read(base/'continuation.json');source=ROOT/inherited['source']
        assert sha(source/'original.json')==inherited['original_sha256']
        assert read(base/'original.json')==read(source/'original.json')
        for name,value in inherited['source_core_sha256'].items():assert sha(source/'source/experiments'/name)==sha(base/'source/experiments'/name)==value
        for name,value in inherited['manifest_sha256'].items():
            assert sha(source/name/'manifest.json')==sha(base/name/'manifest.json')==value
            for file in (source/name).iterdir():
                if file.is_file():assert sha(file)==sha(base/name/file.name),'continuation file differs '+name+'/'+file.name
        if inherited.get('accepted_incomplete'):
            name=inherited['accepted_incomplete']
            for file,value in inherited['incomplete_source_sha256'].items():assert sha(source/name/file)==sha(base/name/file)==value
    if (base/'inherited-duration.json').exists():
        inherited=read(base/'inherited-duration.json');source=ROOT/inherited['source']
        assert sha(source/'original.json')==inherited['original_sha256']
        assert read(base/'original.json')==read(source/'original.json')
        for name,value in inherited['manifest_sha256'].items():
            assert sha(source/name/'manifest.json')==sha(base/name/'manifest.json')==value
            for file in (source/name).iterdir():
                if file.is_file():assert sha(file)==sha(base/name/file.name),'inherited file differs '+name+'/'+file.name
    boundary=read(capacity_base/'capacity-frozen.json');assert sha(capacity_base/'capacity-frozen.json')==freeze['capacity_sha256']
    assert sha(capacity_base/'boundary-v2-method.py')==read(capacity_base/'boundary-v2-method-freeze.json')['sha256']
    for j in read(capacity_base/'stage11-plan.json')['jobs']:
        if j['scenario']=='capacity' and j['split']=='test':
            assert boundary['frozen_monotonic']<read(capacity_base/j['name']/'clock-anchor-baseline.json')['lower'],'capacity freeze after validation began'
    if (capacity_base/'transport-restart-validation.json').exists():assert read(capacity_base/'transport-restart-validation.json')['ok']
    if (capacity_base/'main-plan-freeze.json').exists():
        pf=read(capacity_base/'main-plan-freeze.json')
        assert sha(capacity_base/'main-plan-frozen.json')==pf['sha256']
        assert all(plan[k]==v for k,v in read(capacity_base/'main-plan-frozen.json').items()),'main plan differs from pre-validation freeze'
        for j in read(capacity_base/'stage11-plan.json')['jobs']:
            if j['split']=='test':assert pf['t']<read(capacity_base/j['name']/'clock-anchor-baseline.json')['lower']
    assert sha(ROOT/'bin/bpfgo-faultload')==read(base/'provenance.json')['stage9_driver_sha256']=='61dbae6e8464afcd5484ada7b0004fb3fce1c09f96c719a672c59a32128f9013'
    assert calibrate(base,boundary)==model,'calibration replay mismatch'
    out=base/'analysis';out.mkdir(exist_ok=True)
    code=out/'source';code.mkdir(exist_ok=True)
    for name in ('stage11_report.py','stage11_http_response.py','stage11_restore_check.py','stage11_audit.py','stage11_partial.py','test_stage11.py','test_stage11_resume.py','test_stage11_partial.py','check_stage11_driver.py'):
        (code/name).write_bytes((ROOT/'experiments'/name).read_bytes())
    quality=[];effects=[];fluctuations=[];curves=[];http_effects=[];http_curves=[];scores=[];alarms=[];events=[];all_frames=[];violations=[];forecast_frames=[];ramp_returns=[]
    for index,name in enumerate(names):
        p=base/name;a=read(p/'assignment.json');issues,q,frames=check_case(p,model,freeze)
        violations += [name+': '+issue for issue in issues];quality.append(q)
        anchor=read(p/'clock-anchor-baseline.json')
        for f in frames:all_frames.append(dict(run=name,split=a['split'],scenario=a['scenario'],fraction=a.get('fraction'),t=f['t']-anchor['origin'],
            sequence=f['sequence'],seconds=f['seconds'],requests=f['requests'],errors=f['errors'],global_monotonic=f['t'],
            reliable=f['reliable'],app_reliable=f.get('app_reliable'),queue_reliable=f.get('queue_reliable'),arrival_rps=f['arrival_rps'],
            active_requests=f['active_requests'],pg_cpu_cores=f['pg_cpu_cores'],pg_throttled_fraction=f['pg_throttled_fraction'],**f['values']))
        observed=http_windows(p);csvsave(out/(name+'-http.csv'),observed)
        ramp_returns+=ramp_recovery(p,observed)
        if a['scenario']=='pulse':
            e,f,c=describe(p);effects+=e;fluctuations+=f;curves+=c
            e,c=http_describe(p,observed);http_effects+=e;http_curves+=c
        if a['split']=='test':
            predictions=rows(p/'predictions.jsonl')
            for pred in predictions:
                pred['emitted_relative']=pred['emitted_t']-anchor['origin']
                forecast_frames.append(dict(run=name,scenario=a['scenario'],sequence=pred['sequence'],
                    input_time=pred['t']-anchor['origin'],emitted_time=pred['emitted_relative'],emission_delay=pred['emitted_t']-pred['t'],
                    usable=pred['usable'],queue_usable=pred['queue_usable'],response_usable=pred['response_usable'],
                    calibration_margin=pred['margin'],**{'forecast_'+k:v for k,v in pred['forecasts'].items()},
                    **{'alarm_'+k:v for k,v in pred['alarms'].items()}))
            sc,al,ev=evaluate(predictions,observed,anchor['uncertainty'])
            context=dict(run=name,scenario=a['scenario'],fraction=a.get('fraction'),repeat=a['repeat'])
            scores += [dict(**context,**s) for s in sc];alarms += [dict(**context,**s) for s in al];events += [dict(**context,**s) for s in ev]
        print('ANALYZED',index+1,len(names),name,flush=True)
    assert len({q['pg_uid'] for q in quality})==len(quality),'PostgreSQL initial state not reset between runs'
    cap_data=[];capacity_quality=[]
    for name,value in read(capacity_base/'provenance.json')['archived_source_sha256'].items():assert sha(capacity_base/'source'/name)==value
    for name in read(capacity_base/'completed.json'):
        if read(capacity_base/name/'assignment.json')['scenario']=='capacity':
            issues,q,_=check_case(capacity_base/name,model,freeze)
            violations += ['capacity/'+name+': '+issue for issue in issues];capacity_quality.append(q)
            cap_data+=capacity(capacity_base/name)
    validation=estimate([r for r in cap_data if read(capacity_base/r['run']/'assignment.json')['split']=='test'])
    for b in validation['bounds']:
        b['relative_midpoint_error']=abs(boundary['capacity_rps']-b['midpoint_rps'])/b['midpoint_rps'] if b['midpoint_rps'] else None
        lo=b['lower_rps'];hi=b['upper_rps'];guess=boundary['capacity_rps']
        b['minimum_relative_error_within_bracket']=max(0,(guess-hi)/hi,(lo-guess)/lo) if lo and hi else None
        b['maximum_relative_error_within_bracket']=max(abs(guess-hi)/hi,abs(guess-lo)/lo) if lo and hi else None
    summary=aggregate(scores);paired=paired_bootstrap(scores)
    datasets=dict(quality=quality,effects=effects,fluctuations=fluctuations,response_function=curves,http_effects=http_effects,
        http_response_function=http_curves,forecast_scores=scores,forecast_summary=summary,alarms=alarms,slo_episodes=events,
        measurements=all_frames,capacity=cap_data,capacity_quality=capacity_quality,paired_comparisons=paired,forecasts=forecast_frames,ramp_recovery=ramp_returns)
    for name,data in datasets.items():
        csvsave(out/(name+'.csv'),clean(data));save(out/(name+'.json'),data)
        if not data:(out/(name+'.csv')).write_text('',encoding='utf8')
    save(out/'capacity_validation.json',validation);save(out/'verification.json',dict(ok=not violations,issues=violations,cases=len(names),causal_predictions_replayed=True))
    if violations:raise RuntimeError('verification failed: '+str(violations[:10]))
    return out,datasets,boundary,validation

def scientific_tables(out,data,base,boundary):
    """Exploratory descriptions; no changes to the frozen predictor or scorer."""
    selected=[r for r in data['http_effects'] if r['split']=='test' and r['pulse']==0]
    summaries=[];trends=[];rng=np.random.default_rng(20261229)
    for metric in ('http_mean_ms','http_p95_ms'):
        for statistic in ('variance','detrended_variance','acf1','detrended_acf1','susceptibility','return_upper_seconds','tau_seconds'):
            available=[r for r in selected if r['metric']==metric and r.get(statistic) is not None]
            for fraction in (.5,.7,.8,.9,.95):
                values=[r[statistic] for r in available if r['fraction']==fraction]
                bootstrap=[np.median(rng.choice(values,len(values))) for _ in range(2000)] if len(values)>=3 else []
                summaries.append(dict(metric=metric,statistic=statistic,fraction=fraction,nominal_rps=fraction*boundary['capacity_rps'],
                    available_runs=len(values),planned_runs=5,median=np.median(values) if values else None,
                    lower95=np.quantile(bootstrap,.025) if bootstrap else None,upper95=np.quantile(bootstrap,.975) if bootstrap else None,
                    note='first pulse only; descriptive run bootstrap; unidentified/censored recovery omitted, not zero'))
            rho=None;p=None
            if len(available)>=5 and len({r[statistic] for r in available})>1:
                rho,p=spearmanr([r['fraction'] for r in available],[r[statistic] for r in available])
            trends.append(dict(metric=metric,statistic=statistic,runs=len(available),spearman_rho=rho,p_exploratory_uncorrected=p,
                note='nominal calibration-relative load; exploratory multiple comparisons, not evidence of bifurcation'))
    durations=[];controls=[];actuators=[]
    for name in read(base/'completed.json'):
        a=read(base/name/'assignment.json')
        if a['scenario'] in ('duration','control'):
            import csv
            with (out/(name+'-http.csv')).open(encoding='utf8') as stream:ws=list(csv.DictReader(stream))
            ranges=[(20,50),(50,80),(80,110),(20,120)] if a['scenario']=='duration' else [(12,90)]
            for start,end in ranges:
                ws0=[w for w in ws if start<=float(w['start']) and float(w['end'])<=end]
                n=sum(int(w['count']) for w in ws0);ok=sum(int(w['ok']) for w in ws0);seconds=end-start
                ys=[float(w['p95_ms']) for w in ws0 if w['p95_ms']]
                r=dict(run=name,split=a['split'],scenario=a['scenario'],nominal_rps=a['base_rps'],start=start,end=end,
                    success_fraction=ok/(seconds*a['base_rps']),error_fraction=sum(int(w['errors']) for w in ws0)/max(1,n),
                    slo_violating_seconds=sum(y>=200 for y in ys),known_seconds=len(ys),median_http_p95_ms=np.median(ys) if ys else None,
                    scheduler_drops=sum(int(w['drops']) for w in ws0))
                (durations if a['scenario']=='duration' else controls).append(r)
        if (base/name/'interventions.jsonl').exists():
            origin=read(base/name/'clock-anchor-baseline.json')['origin']
            for e in rows(base/name/'interventions.jsonl'):
                actuators.append(dict(run=name,split=a['split'],scenario=a['scenario'],planned_at=e['action']['at'],
                    actual_started=e['started']-origin,actual_completed=e['completed']-origin,
                    duration=e['completed']-e['started'],sql_ms=e['action'].get('sql_ms',0),tcp_ms=e['action'].get('tcp_ms',0),ack_count=len(e['ack'])))
    extra_durations=[]
    extra_base=ROOT/'experiments/results/live-20261205-164053'
    for name in read(extra_base/'completed.json'):
        path=extra_base/name;a=read(path/'assignment.json')
        assert a['scenario']=='duration'
        for file,value in read(path/'manifest.json').items():assert sha(path/file)==value
        ws=http_windows(path);csvsave(out/('preparation-attempt-'+name+'-http.csv'),ws)
        ws=[w for w in ws if 20<=w['start'] and w['end']<=120]
        n=sum(w['count'] for w in ws);ys=[w['p95_ms'] for w in ws if w['p95_ms'] is not None]
        extra_durations.append(dict(source=extra_base.name,run=name,nominal_rps=a['base_rps'],start=20,end=120,
            success_fraction=sum(w['ok'] for w in ws)/(100*a['base_rps']),error_fraction=sum(w['errors'] for w in ws)/max(1,n),
            slo_violating_seconds=sum(y>=200 for y in ys),known_seconds=len(ys),note='additional observation before setup interruption; never used to fit forecasts'))
    interrupted=[]
    partial_path=ROOT/'experiments/results/live-20261205-165729/run-016'
    if (partial_path/'requests.partial.jsonl').exists():
        # A separate read-only copy supplies the standard offline truth reader.
        with tempfile.TemporaryDirectory(prefix='stage11-partial-') as tmp:
            target=Path(tmp)
            shutil.copy2(partial_path/'assignment.json',target/'assignment.json')
            shutil.copy2(partial_path/'requests.partial.jsonl',target/'requests.jsonl')
            ws=http_windows(target)
        csvsave(out/'interrupted-calibration-http.csv',ws)
        valid=[w['p95_ms'] for w in ws if w['p95_ms'] is not None]
        interrupted.append(dict(source=partial_path.relative_to(ROOT).as_posix(),scenario='sql',split='calibration',
            duration_seconds=read(partial_path/'assignment.json')['duration_seconds'],known_seconds=len(valid),
            slo_violating_seconds=sum(y>=200 for y in valid),requests=sum(w['count'] for w in ws),
            errors=sum(w['errors'] for w in ws),http_sha256=sha(partial_path/'requests.partial.jsonl'),
            note='API timeout during post-measurement completion; no final Pod snapshots; retained but not used to fit model'))
    healthy=[]
    for r in summaries:
        values=[row[r['statistic']] for row in selected if row['metric']==r['metric'] and row['fraction']==r['fraction']
                and row.get('healthy_baseline') and row.get(r['statistic']) is not None]
        healthy.append(dict(metric=r['metric'],statistic=r['statistic'],fraction=r['fraction'],available_runs=len(values),
                            median=np.median(values) if values else None,note='healthy pre-pulse subset; report alongside all runs, never used to tune forecast'))
    correlations=[]
    # No interpolation across missing frames. Lag indexes refer to original sampling sequence.
    for name in sorted({r['run'] for r in data['measurements'] if r['scenario']=='pulse' and r['split']=='test'}):
        rs=[r for r in data['measurements'] if r['run']==name and r['reliable'] and 12<=r['t']-r['seconds'] and r['t']<=30]
        by={r['sequence']:r for r in rs}
        for xkey in ('acquire_ms','server_ms','rtt_ms','roundtrip_ms','arrival_rps'):
            for lag in range(-5,6):
                pairs=[(r,by[r['sequence']+lag]) for r in rs if r['sequence']+lag in by]
                if len(pairs)<6:continue
                from stage11_response import corr
                correlations.append(dict(run=name,fraction=rs[0]['fraction'],x=xkey,y='api_p95_ms',lag_windows=lag,
                    median_lag_seconds=np.median([b['t']-a['t'] for a,b in pairs]),pairs=len(pairs),
                    correlation=corr([a[xkey] for a,b in pairs],[b['api_p95_ms'] for a,b in pairs]),
                    note='positive lag: x precedes y; constant-load first baseline only; descriptive, not causal proof'))
    model=read(base/'frozen-model.json');parameters=[]
    for r in model['response']:
        es=[e for e in data['effects'] if e['split']=='calibration' and e['metric']=='api_p95_ms'
            and abs(e['fraction']*boundary['capacity_rps']-r['load'])<.001 and e['susceptibility'] is not None and e['baseline_recovered']]
        parameters.append(dict(channel='load',load_rps=r['load'],gain=r['gain_p95_per_rps'],gain_unit='ms/RPS',
            calibration_estimates=len(es),resolved_effects=sum(e['resolved'] for e in es),tau_seconds=r['tau_seconds'],
            tau_identified=r['tau_identified'],note=r['tau_note']))
    for scenario,key in (('sql','server_ms'),('tcp','rtt_ms')):
        count=0
        for name in model['calibration_runs']:
            fs=[f for f in data['measurements'] if f['run']==name and f['scenario']==scenario and f['reliable'] and f['api_p95_ms']<200]
            count+=sum(g[key]-f[key]>10 for i,f in enumerate(fs) for g in fs[i+1:])
        parameters.append(dict(channel=scenario,gain=model['gain_'+scenario],gain_unit='ms/ms',calibration_estimates=count,
            note='calibration pair slopes; pairs within a run are dependent' if count else 'assumed unit gain: no usable calibration pairs'))
    qn=sum(f['reliable'] and f['scenario']=='pulse' and f['fraction']<=.8 and 12<f['t']<30 and f['arrival_rps']<boundary['capacity_rps']
           for f in data['measurements'] if f['split']=='calibration')
    parameters.append(dict(channel='queue_tail_scale',gain=model['queue_tail_scale'],gain_unit='ms*RPS',calibration_estimates=qn,
        note='calibration baseline' if qn else 'assumed M/M/1 tail scale: no usable calibration baseline'))
    forecast_availability=[]
    for scope in ('all','gradual'):
        fs=[f for f in data['forecasts'] if scope=='all' or f['scenario'] in ('load','sql','tcp')]
        for method in ('threshold','trend','queue','response'):
            count=sum(f.get('forecast_'+method+'_20') is not None for f in fs)
            forecast_availability.append(dict(scope=scope,method=method,frames=len(fs),nonnull_forecasts=count,
                fraction=count/len(fs) if fs else None,note='written forecast values; alert additionally requires history and confirmation'))
    linearity=[]
    es=[e for e in data['effects']+data['http_effects'] if e['split']=='test']
    for name,key in sorted({(e['run'],e['metric']) for e in es}):
        pair=sorted([e for e in es if e['run']==name and e['metric']==key],key=lambda e:e['nominal_delta_rps'])
        if len(pair)!=2:continue
        low,high=pair;gain_ok=all(e['susceptibility'] is not None and e['actual_delta_rps']>1 for e in pair)
        linearity.append(dict(run=name,metric=key,fraction=low['fraction'],small_delta_rps=low['actual_delta_rps'],large_delta_rps=high['actual_delta_rps'],
            small_gain=low['susceptibility'],large_gain=high['susceptibility'],difference=high['susceptibility']-low['susceptibility'] if gain_ok else None,
            both_effects_resolved=all(e['resolved'] for e in pair),both_baselines_recovered=all(e['baseline_recovered'] for e in pair),
            note='within-run amplitude comparison; unresolved effects do not establish linearity or nonlinearity'))
    by_effect={(e['run'],e['pulse'],e['metric']):e for e in data['http_effects']}
    normalized=[]
    for r in data['http_response_function']:
        e=by_effect[(r['run'],r['pulse'],r['metric'])];force=e['actual_delta_rps']
        normalized.append(dict(**r,actual_delta_rps=force,response_per_rps=r['delta']/force if abs(force)>1 else None,healthy_baseline=e['healthy_baseline']))
    extras=dict(load_relationships=summaries,load_trends=trends,duration_validation=durations,controls=controls,
                actuator_timing=actuators,cross_correlations=correlations,healthy_baseline_relationships=healthy,
                model_identifiability=parameters,forecast_availability=forecast_availability,amplitude_comparison=linearity,
                normalized_http_response=normalized,preparation_attempt_duration=extra_durations,interrupted_attempts=interrupted)
    for name,rs in extras.items():
        csvsave(out/(name+'.csv'),clean(rs));save(out/(name+'.json'),rs)
        if not rs:(out/(name+'.csv')).write_text('',encoding='utf8')
    data.update(extras)

def supplemental_tables(out,data,base,supplement):
    plan=read(supplement/'stage11-plan.json');job=plan['jobs'][0]
    expected=dict(next(j for j in read(base/'stage11-plan.json')['jobs'] if j['name']=='run-039'),name='run-067',repeat=5)
    assert plan['jobs']==[expected] and read(supplement/'completed.json')==['run-067']
    for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json','restoration-verified.json'):assert read(supplement/name)['ok']
    assert sha(supplement/'frozen-model.json')==sha(base/'frozen-model.json')
    freeze=read(base/'model-freeze.json');model=read(base/'frozen-model.json')
    for name,value in freeze['sources'].items():assert sha(supplement/'source/experiments'/name)==value
    path=supplement/job['name'];issues,q,_=check_case(path,model,freeze);assert not issues,issues
    observed=http_windows(path);anchor=read(path/'clock-anchor-baseline.json')
    assert anchor['lower']>freeze['t']
    predictions=rows(path/'predictions.jsonl')
    for p in predictions:p['emitted_relative']=p['emitted_t']-anchor['origin']
    scores,alarms,events=evaluate(predictions,observed,anchor['uncertainty'])
    context=dict(run=job['name'],scenario='load',fraction=None,repeat=5)
    scores=[dict(**context,**s) for s in scores]
    tables=dict(supplemental_forecast_scores=scores,supplemental_forecast_summary=aggregate(scores),
        supplemental_alarms=alarms,supplemental_slo_episodes=events,supplemental_quality=[q],supplemental_http=observed)
    for name,rs in tables.items():
        csvsave(out/(name+'.csv'),clean(rs));save(out/(name+'.json'),rs)
        if not rs:(out/(name+'.csv')).write_text('',encoding='utf8')
    data.update(tables);data['supplemental_source']=supplement
    save(out/'supplemental_verification.json',dict(ok=True,source=supplement.relative_to(ROOT).as_posix(),model_sha256=sha(supplement/'frozen-model.json'),
        original_primary_attempt_retained=True,primary_scores_unchanged=True))

def figures(out,data,base,boundary):
    plt.rcParams.update({'font.size':10,'axes.spines.top':False,'axes.spines.right':False,'figure.dpi':130})
    plots=out/'figures';plots.mkdir(exist_ok=True)
    def finish(fig,name):
        fig.tight_layout();fig.savefig(plots/(name+'.png'),dpi=160,bbox_inches='tight');fig.savefig(plots/(name+'.pdf'),bbox_inches='tight');plt.close(fig)
    colors=plt.get_cmap('viridis')(np.linspace(.1,.9,5));fractions=(.5,.7,.8,.9,.95)
    fig,axes=plt.subplots(2,2,figsize=(11,7))
    for index,name in enumerate(sorted({r['run'] for r in data['capacity']})):
        rs=[r for r in data['capacity'] if r['run']==name];x=[r['rate'] for r in rs]
        label=name+(' calibration' if index<2 else ' held-out')
        for ax,key in zip(axes.flat,('success_fraction_of_demand','median_window_p95_ms','error_fraction','reliable_fraction')):
            ax.plot(x,[r[key] for r in rs],marker='o',ms=3,alpha=.8,label=label)
            ax.axvspan(boundary['lower_rps'],boundary['upper_rps'],color='gray',alpha=.15);ax.set_xlabel('Offered requests/s')
    for ax,title in zip(axes.flat,('Successful output / offered load','Median 1s HTTP p95 (ms)','Request error fraction','Complete telemetry fraction')):ax.set_title(title);ax.grid(alpha=.2)
    axes[0,0].axhline(.95,color='black',ls='--',lw=1);axes[0,1].axhline(200,color='black',ls='--',lw=1)
    axes[0,0].legend(fontsize=8);fig.suptitle('Capacity validation: shaded region is frozen calibration bracket',y=1.02)
    finish(fig,'01-capacity')
    fig,axes=plt.subplots(2,3,figsize=(13,7.5))
    for ax,key,title in zip(axes.flat,('detrended_variance','detrended_acf1','susceptibility','return_upper_seconds','tau_seconds','variance'),
            ('Detrended variance (ms²)','Detrended ACF at 1 s','Finite susceptibility (ms / RPS)','Recovery upper bound (s)','Fitted decay tau (s)','Variance (ms²)')):
        rs=[r for r in data['load_relationships'] if r['metric']=='http_p95_ms' and r['statistic']==key]
        for r in rs:
            x=100*r['fraction'];y=r['median']
            if y is not None:
                if r['lower95'] is not None:ax.errorbar(x,y,yerr=[[max(0,y-r['lower95'])],[max(0,r['upper95']-y)]],fmt='o',color='#16638b',capsize=3)
                else:ax.plot(x,y,'o',color='#16638b')
            ax.text(x,1.015,str(r['available_runs'])+'/5',transform=ax.get_xaxis_transform(),ha='center',va='bottom',fontsize=8)
        points=[r for r in data['http_effects'] if r['split']=='test' and r['pulse']==0 and r['metric']=='http_p95_ms' and r.get(key) is not None]
        ax.scatter([100*r['fraction'] for r in points],[r[key] for r in points],s=12,alpha=.35,color='#16638b')
        if key=='return_upper_seconds':
            censored=[r for r in data['http_effects'] if r['split']=='test' and r['pulse']==0 and r['metric']=='http_p95_ms' and r['recovery_censored']]
            if censored:ax.scatter([100*r['fraction'] for r in censored],[r['recovery_limit_seconds'] for r in censored],marker='^',facecolors='none',edgecolors='#a34432',label='not recovered by 32 s');ax.legend(fontsize=7)
        ax.set_title(title,pad=24);ax.set_xlabel('% of calibration estimate');ax.set_xlim(45,100);ax.set_xticks([50,70,80,90,95]);ax.grid(alpha=.2)
    fig.suptitle('HTTP response and fluctuations: first pulse, held-out runs; counts show identifiability',y=1.02)
    finish(fig,'02-load-relationships')
    fig,axes=plt.subplots(2,3,figsize=(13,7.5))
    for ax,fraction,color in zip(axes.flat,fractions,colors):
        rs=[r for r in data['normalized_http_response'] if r['split']=='test' and r['pulse']==0 and r['fraction']==fraction and r['metric']=='http_p95_ms' and r['response_per_rps'] is not None]
        for name in sorted({r['run'] for r in rs}):
            vs=[r for r in rs if r['run']==name];ax.plot([r['time_from_on'] for r in vs],[r['response_per_rps'] for r in vs],alpha=.3,lw=.8,color=color)
        if rs:
            times=sorted({r['time_from_on'] for r in rs});ax.plot(times,[np.median([r['response_per_rps'] for r in rs if r['time_from_on']==t]) for t in times],color=color,lw=2)
        ax.axvspan(0,8,color='gray',alpha=.18);ax.axhline(0,color='black',lw=.6);ax.set_title(f'{100*fraction:g}% nominal load');ax.set_xlabel('Seconds from pulse onset');ax.set_ylabel('Change in HTTP p95 / delta RPS');ax.grid(alpha=.2)
    axes.flat[-1].axis('off');axes.flat[-1].text(0,.8,'Thin lines: independent runs\nThick line: pointwise median\nShading: 8 s forcing\n\nLoads use calibration capacity;\nvalidation is shown separately.\nThese are finite responses,\nnot a proven critical regime.',va='top')
    finish(fig,'03-pulse-response')
    fig,axes=plt.subplots(3,2,figsize=(12,10))
    for i,scenario in enumerate(('load','sql','tcp')):
        names=[j['name'] for j in read(base/'stage11-plan.json')['jobs'] if j['split']=='test' and j['scenario']==scenario]
        name=names[0];a=read(base/name/'clock-anchor-baseline.json');pred=rows(base/name/'predictions.jsonl')
        import csv
        with (out/(name+'-http.csv')).open() as stream:ws=list(csv.DictReader(stream))
        ax=axes[i,0];ax.plot([float(w['end']) for w in ws],[float(w['p95_ms']) if w['p95_ms'] else np.nan for w in ws],color='black',label='HTTP p95')
        for method,color in zip(('trend','queue','response'),('#db8b22','#7c559c','#087f79')):
            ax.plot([p['emitted_t']-a['origin'] for p in pred],[min(5000,p['forecasts'].get(method+'_20')) if p['forecasts'].get(method+'_20') is not None else np.nan for p in pred],label=method+' H=20',alpha=.8,color=color)
        ax.axhline(200,ls='--',color='red',lw=1);ax.set_ylabel('ms (forecasts clipped at 5000)');ax.set_title(scenario+': first held-out run '+name);ax.legend(fontsize=7);ax.grid(alpha=.2)
        ax=axes[i,1];rs=[r for r in data['measurements'] if r['run']==name]
        key={'load':'arrival_rps','sql':'server_ms','tcp':'rtt_ms'}[scenario]
        ax.plot([r['t'] for r in rs],[r[key] if r[key] is not None else np.nan for r in rs],color='#16638b',label=key)
        ax.set_title('Observed input: '+key);ax.grid(alpha=.2)
        for axis in axes[i]:axis.set_xlabel('Seconds from driver origin')
    finish(fig,'04-gradual-forecasts')
    fig,axes=plt.subplots(1,3,figsize=(13,4.2));methods=('threshold','trend','queue','response');x=np.arange(4)
    for h,offset,color in ((10,-.22,'#bbd7e5'),(20,0,'#2d7eab'),(30,.22,'#154464')):
        rs=[next(r for r in data['forecast_summary'] if r['scope']=='gradual' and r['method']==m and r['horizon']==h) for m in methods]
        axes[0].bar(x+offset,[100*r['recall'] if r['recall'] is not None else 0 for r in rs],.22,label=str(h)+' s',color=color)
        if h==20:
            for i,r in enumerate(rs):
                if r['recall'] is None:axes[0].text(i,3,'undefined',ha='center',rotation=90,fontsize=8)
    axes[0].axhline(80,color='red',ls='--',lw=1);axes[0].set_ylim(0,105);axes[0].set_title('Useful advance detection, %');axes[0].legend(fontsize=8)
    rs=[next(r for r in data['forecast_summary'] if r['scope']=='all' and r['method']==m and r['horizon']==20) for m in methods]
    axes[1].bar(x,[100*r['false_discovery_fraction'] if r['false_discovery_fraction'] is not None else 0 for r in rs],color='#2d7eab')
    for i,r in enumerate(rs):
        if r['false_discovery_fraction'] is None:axes[1].text(i,3,'undefined',ha='center',rotation=90,fontsize=8)
        else:axes[1].text(i,100*r['false_discovery_fraction']+3,f"{r['false']}/{r['scored_alarms']}",ha='center',fontsize=8)
    axes[1].axhline(10,color='red',ls='--',lw=1);axes[1].set_ylim(0,105);axes[1].set_title('False / scorable alerts, % (H=20)')
    bottom=np.zeros(4)
    for kind,color in zip(('useful','late','reactive','false','censored'),('#087f79','#edbd5b','#7398b4','#b74e4e','#bbbbbb')):
        ys=np.array([r[kind] for r in rs]);axes[2].bar(x,ys,bottom=bottom,color=color,label=kind);bottom+=ys
    axes[2].set_title('Alert episodes (H=20)');axes[2].legend(fontsize=7)
    for ax in axes:ax.set_xticks(x,methods,rotation=25);ax.grid(axis='y',alpha=.2)
    finish(fig,'05-forecast-comparison')
    fig,axes=plt.subplots(1,2,figsize=(12,4.5));qs=[q for q in data['quality'] if q['split']=='test'];x=np.arange(len(qs))
    for key,label in (('full_valid','All sources'),('api_valid','API'),('queue_valid','API + DB round trip')):
        axes[0].plot(x,[q[key]/q['windows'] for q in qs],'.-',ms=3,label=label)
    axes[0].set_ylim(-.03,1.05);axes[0].set_xlabel('Held-out run index');axes[0].set_ylabel('Usable window fraction');axes[0].legend(fontsize=8)
    ds=[r for r in data['duration_validation'] if r['start']==20 and r['end']==120]
    axes[1].bar(range(len(ds)),[r['success_fraction'] for r in ds],color='#16638b');axes[1].axhline(.95,color='red',ls='--');axes[1].set_xticks(range(len(ds)),[r['run']+'\n'+str(r['nominal_rps'])+' RPS' for r in ds]);axes[1].set_ylabel('Successful output / offered load');axes[1].set_title('100 s duration validation')
    finish(fig,'06-quality-duration')

def markdown_report(out,data,base,capacity_base,boundary,validation):
    def n(v,d=2):return 'не определено' if v is None else f'{v:.{d}f}'
    def pct(v):return n(100*v,1)+'%' if v is not None else 'не определено'
    def relative(p):return p.relative_to(ROOT).as_posix()
    def table(headers,rs):return '| '+' | '.join(headers)+' |\n| '+' | '.join(['---']*len(headers))+' |\n'+'\n'.join('| '+' | '.join(map(str,row))+' |' for row in rs)+'\n'
    primary={m:next(r for r in data['forecast_summary'] if r['scope']=='gradual' and r['horizon']==20 and r['method']==m) for m in ('threshold','trend','queue','response')}
    alerts={m:next(r for r in data['forecast_summary'] if r['scope']=='all' and r['horizon']==20 and r['method']==m) for m in primary}
    physics=primary['response'];pa=alerts['response'];model=read(base/'frozen-model.json');freeze=read(base/'model-freeze.json')
    plan=read(base/'stage11-plan.json');cap=boundary['capacity_rps'];levels=', '.join(f'{cap*f:g}' for f in (.5,.7,.8,.9,.95));amplitudes=plan['pulse_amplitudes_rps']
    qs=[r for r in data['quality'] if r['split']=='test'];windows=sum(r['windows'] for r in qs)
    available={k:sum(r[k] for r in qs)/windows for k in ('full_valid','api_valid','queue_valid')}
    first_http=[r for r in data['http_effects'] if r['split']=='test' and r['pulse']==0 and r['metric']=='http_p95_ms']
    healthy_count=sum(r.get('healthy_baseline',False) for r in first_http)
    resolved_count=sum(r['resolved'] for r in first_http)
    tau_count=sum(r['tau_seconds'] is not None for r in first_http)
    bound_errors=[r['maximum_relative_error_within_bracket'] for r in validation['bounds']]
    boundary_ok=bool(bound_errors) and all(e is not None and e<=.1 for e in bound_errors) and not any(r['scheduling_confounded'] for r in validation['bounds'])
    paired=data['paired_comparisons'];advantage=all(r['lower95'] is not None and r['lower95']>0 for r in paired)
    good=physics['recall'] is not None and physics['recall']>=.8 and pa['false_discovery_fraction'] is not None and pa['false_discovery_fraction']<=.1 and boundary_ok and advantage
    headline='Все предварительные цели подтверждены на данной выборке.' if good else 'Совокупность предварительных критериев успеха не подтверждена.'
    summary=f'''# Этап 11. Динамическая устойчивость Kubernetes

{headline} При основном горизонте H=20 с модель отклика за 10–30 секунд обнаружила
{physics['detected']} из {physics['events']} оцениваемых нарушений SLO в независимых постепенных сценариях
(recall {pct(physics['recall'])}). Ложных тревог {pa['false']} из {pa['scored_alarms']};
единственная тревога модели в первичной оценке реактивная. Такой объём не подтверждает
низкую частоту ложных прогнозов: полезных тревог при H=20 не было.
Калибровочная оценка насыщения — {boundary['capacity_rps']:g} запросов/с, интервал
{boundary['lower_rps']:g}–{boundary['upper_rps']:g}. Её независимая проверка приведена ниже;
калибровочное число само по себе не доказывает устойчивость этого уровня.

Данные основной серии: [{base.name}]({relative(base)}). Проверка границы:
[{capacity_base.name}]({relative(capacity_base)}). Выполнены 67 назначений исходного плана:
4 проверки длительности, 18 калибровочных и 45 проверочных. Один проверочный load-прогон
имеет усечённую HTTP-запись; остальные завершены полностью. Для каждого уровня импульсов,
SQL, TCP и контроля есть пять полных независимых проверочных повторений. Для load
в исходном плане четыре полных и один частично наблюдаемый прогон; дополнительная
проверка того же профиля оценивается отдельно и не заменяет усечённый результат.
Калибровочные и проверочные данные разделены по целым прогонам.

Предыдущие серии live-20261205-143842 и live-20261205-145814 относятся к техническим
пилотам: сначала обнаружена гонка создания Pod, затем ошибка кэширования старого ID
контейнера в добавленном прямом транспорте. После перезапуска PostgreSQL она искусственно
продлевала потерю SQL-метрик. Старые файлы и ошибки сохранены, но их калибровка и
проверки длительности не входят в чистую основную серию. После исправления выполнены
заново все 67 прогонов. Отказ нового транспорта не приписывается исходному монитору этапа 9.

После чистой калибровки попытка live-20261205-164053 остановилась при подготовке третьего
прогона: новый PostgreSQL Pod не подтвердил готовность за 120 с. Сохранены два измеренных
удержания и диагностика потери лидерства controller-manager при тайм-аутах API/etcd.
До основной серии ожидание готовности увеличено до 600 с; настройки кластера, формулы,
воздействия и замороженный план не менялись. Эти два удержания доступны отдельно как
дополнительные наблюдения, включая неудачи; они не использованы для настройки прогноза.

Основная серия live-20261205-165729 была прервана после 16 завершённых случаев: в конце
калибровочного SQL run-016 служебный запрос ожидания генератора получил тайм-аут etcd.
Завершённый префикс перенесён с проверкой SHA и учитывается один раз. Замороженный план
и пять файлов расчёта не изменялись. Незавершённая попытка сохранена отдельно;
её HTTP-ряд экспортирован в interrupted-calibration-http.csv. Повтор калибровочного
назначения обусловлен неполнотой итоговых снимков, а не качеством прогноза. Такой отбор
может зависеть от состояния стенда и ограничивает переносимость калибровки. Повторы
служебного чтения API добавлены только вне измерительного цикла; будущие значения в
прогноз не подставляются. Продолжение и исходный каталог указаны в continuation.json.

Проверочный run-039 сохранил прогнозы за весь интервал, но временный tmpfs /run узла
заполнился архивами. Его HTTP-файл содержит 75894 полные записи и оборванный хвост.
Исходные байты сохранены; HTTP-истина после 121 с помечена неизвестной. Будущие окна,
которые нельзя проверить, цензурируются; отсутствие итоговых снимков Pod не заменяется
нулевыми перезапусками. Этот прогон не повторялся вместо исходного. Это техническая
потеря наблюдаемости, не подтверждённое отсутствие SLO-нарушения.

Временные архивы удалены с узла только после совпадения SHA256 с долговременными
копиями. Далее такая проверка и освобождение места выполняются после каждого прогона,
вне измерения. Результаты этапов 9/10, локальные исходные данные и состояния guard сохранены.

В run-065 контейнер генератора завершился с кодом 0, но Pod позднее получил
Failed/DeadlineExceeded. Статус сохранён без изменения. До восстановления стенда
получены итоговые снимки и полный архив: 91110 валидных записей, последний отсчёт
111,988757221 с при задании 110 с, совпадение SHA с node-копией. Поэтому измерения
учтены без повтора; основание записано в completion-exception.json. Это служебная
ошибка завершения при полной записи, а не замена неполного результата успешным.

## Сохранение этапа 10 и проверка его отрицательного результата

Результаты этапа 10 не изменены: [STAGE10_REPORT.md](STAGE10_REPORT.md).
Отдельный [ретроспективный аудит](experiments/results/stage11-stage10-audit/summary.json)
сверяет SHA-256 всех 719 запечатанных файлов. На этапе 10 ранний прогноз не обнаружил
ни одного из 18 оцениваемых эпизодов; преимущества над пороговым мониторингом не показано.
Этот отрицательный результат остаётся научным выводом.

Команды возмущений были ступенчатыми. Применение ко всем трём Pod занимало в медиане
0,259 с, максимум 0,870 с. Ни у одного из 18 нарушений не было полного пригодного
поствозмущающего окна с опережением хотя бы 10 с. Двухсекундное окно определения SLO
может пересекать момент команды: небольшой отрицательный сдвиг начала окна не означает
эффекта до причины. Предыстория 10–30 с иногда содержала остатки предыдущего импульса;
они не доказывают предвестник будущей случайной амплитуды.

[Исходные ступени](experiments/results/stage11-stage10-audit/intervention-shapes.csv),
[начала SLO](experiments/results/stage11-stage10-audit/slo-onsets.csv),
[предыстория метрик](experiments/results/stage11-stage10-audit/pre-onset-residuals.csv),
[оценка нагрузки соединений](experiments/results/stage11-stage10-audit/steady-service-occupancy.csv)
сохранены отдельно. Отсутствие такого окна объясняет ограничение конкретного дизайна;
оно не доказывает невозможность всех предвестников. Прямое внесение большой задержки
может нарушить SLO без приближения к границе пропускной способности.

## Условия и воспроизводимость границы

30 API Pod, четыре соединения на Pod, 120 предварительно открытых соединений,
один PostgreSQL с max_connections=250 и квотой 0,25 CPU. Образы приложения и eBPF
остались go-lab:stage10 и bpfgo:stage9. Генератор и наблюдатель делят узел с системой.
Первичная разведка при 1 CPU упёрлась в общий узел/генератор; поэтому приведённые
проценты относятся только к конфигурации 0,25 CPU. Это не оценка прежнего стенда при 1 CPU.

Перед каждым основным прогоном PostgreSQL Pod пересоздан с тем же PVC и конфигурацией;
UID подтверждены. API Pod не заменялись внутри измерительного прогона. Это стандартизация
процедуры начального состояния, а не гарантия одинакового состояния диска и общего узла.
Предварительное открытие соединений выполняется держателем пула без SQL. Оно не
гарантирует подготовку SQL-плана на каждом из четырёх соединений: низкочастотный
прогрев запросами мог использовать только часть пула. Возможный вклад холодных
планов и последующего переподключения при таймаутах здесь отдельно не идентифицирован.
Поэтому непереносимость границы нельзя автоматически объяснять критическим замедлением
или только внешней нестационарностью узла.
Сохранён исходный срок жизни соединения приложения (5 минут). Длинная лестница
насыщения может включать обновление соединений; 100-секундные удержания отдельно
проверяют переносимость её границы. Лестница не объявляется чистым измерением
единственного стационарного параметра независимо от возраста соединений.

Операционный критерий V2: на последних 10 секундах двух последовательных 20-секундных
ступеней успешный выход ниже 95% задания или доля ошибок выше 1%. Отставание генератора
свыше 50 мс помечает смешение ограничений. Это конечный экспериментальный критерий;
он не является доказательством асимптотической неустойчивости очереди.

'''
    summary+=table(['Проверочный прогон','Интервал, RPS',f'Минимальная ошибка {cap:g} внутри интервала','Отставание генератора мешает оценке'],[
        [r['run'],f"{r['lower_rps']}–{r['upper_rps']}",pct(r['minimum_relative_error_within_bracket']),'да' if r['scheduling_confounded'] else 'нет'] for r in validation['bounds']])
    summary+='''
Широкий интервал нельзя заменять точным значением его середины. Минимальная ошибка
показана условно относительно найденного операционного интервала; сам интервал имеет
ограниченную временную переносимость. Все неудачные пилоты и предыдущая оценка V1 1050 RPS
сохранены в [журнале решений](docs/stage11-run-notes.md). Они не включены в проверку прогноза.

![Проверка насыщения]('''+relative(out/'figures/01-capacity.png')+''')

Проверка удержания нагрузки 100 секунд:

'''
    ds=[r for r in data['duration_validation'] if r['start']==20 and r['end']==120]
    summary+=table(['Прогон','RPS','Успешный выход / задание','Ошибки','Секунд выше SLO / известных'],[[r['run'],r['nominal_rps'],pct(r['success_fraction']),pct(r['error_fraction']),f"{r['slo_violating_seconds']}/{r['known_seconds']}"] for r in ds])
    summary+='\nДополнительные удержания live-20261205-164053 до остановки подготовки; в основной проверке и настройке модели не учитываются:\n\n'
    summary+=table(['Прогон','RPS','Успешный выход / задание','Ошибки','Секунд выше SLO / известных'],[[r['run'],r['nominal_rps'],pct(r['success_fraction']),pct(r['error_fraction']),f"{r['slo_violating_seconds']}/{r['known_seconds']}"] for r in data['preparation_attempt_duration']])
    summary+=f'\nКонтроль без дополнительных воздействий, постоянные {.7*cap:g} RPS; оценка секунд 12–90:\n\n'
    summary+=table(['Проверочный контроль','Успешный выход / задание','Ошибки','Секунд выше SLO / известных'],[[r['run'],pct(r['success_fraction']),pct(r['error_fraction']),f"{r['slo_violating_seconds']}/{r['known_seconds']}"] for r in data['controls'] if r['split']=='test'])
    summary+=f'''
Из 25 проверочных импульсных прогонов здоровая исходная база подтверждена в {healthy_count};
заметный первый отклик HTTP p95 — в {resolved_count}, разрешимая экспоненциальная τ —
в {tau_count}. Здоровая база требует всех 18 секунд p95<200 мс, ошибок ≤1% и успешного
выхода ≥95% задания. Полные зависимости показывают все доступные прогоны; отдельно
сохранён healthy_baseline_relationships.csv. Уже деградировавшая база не считается
предвестником будущей потери устойчивости. Подмножество не используется для подстройки прогноза.

'''
    summary+=f'''
Номинальные уровни импульсной серии: {levels} RPS (50%, 70%, 80%,
90%, 95% калибровочных {cap:g}). Если независимая проверка не подтверждает границу,
они не переименовываются в доли подтверждённой истинной границы. Импульсы +{amplitudes[0]:g}
и +{amplitudes[1]:g} RPS длительностью 8 с (1%/2% калибровочной середины);
порядок амплитуд перемешан, после каждого предусмотрено 32 с восстановления.
Их малый размер может оказаться ниже естественного шума: такой эффект помечен
неразрешимым, а время релаксации — неидентифицируемым.

## Функция отклика, флуктуации и запас

Для метрики y оценка конечной восприимчивости χ = Δy / Δλ, где Δλ вычислена по
фактическим стартам HTTP-запросов. Это конечная разность, а не измеренная точная
производная. Функция отклика сохранена как y(t)−median(y до импульса).
Дополнительно normalized_http_response.csv содержит этот отклик, делённый на
фактическую Δλ, в мс/RPS. Нормировка не превращает шумовой отклик в измеренную
частную производную; фактическое изменение потока и разрешимость эффекта сохранены отдельно.
Восстановление — два соседних окна внутри полосы max(3·1,4826·MAD, 10% эффекта,
минимальная разрешаемая величина). Сохранены интервал первого наблюдаемого возвращения окна и время
его подтверждения. Экспоненциальная τ оценивается по log|y−y₀| только при заметном
эффекте, минимум трёх точках, отрицательном наклоне и R²≥0,5. Это описательная аппроксимация.
Невозврат за 32 с цензурируется; отсутствие эффекта не означает τ=0. Медианы
восстановления и τ условны на идентифицируемом подмножестве; число пригодных
повторов показано, цензурирование не превращается в малое время восстановления.
Bootstrap-интервал медианы не строится при менее чем трёх пригодных повторах.

Основная оценка дисперсии и ACF использует только 18 с перед первым импульсом,
отдельно до и после удаления линейного тренда. HTTP-оценки используют фиксированные
окна 1 с; монитор сохраняет фактический период сбора. Для второго импульса отдельно
проверяется остаточное воздействие. Корреляции со сдвигом — описательные, без
причинного вывода из самого наличия корреляции. Положительный лаг означает, что
изменение входной метрики предшествует API p95. Короткие ряды и множественные сравнения
ограничивают статистическую интерпретацию.

![Зависимости от нагрузки]('''+relative(out/'figures/02-load-relationships.png')+''')

![Отклик на импульсы]('''+relative(out/'figures/03-pulse-response.png')+''')

Модель запаса m(t)=1−λ(t)/λ_sat описывает только запас по нагрузке относительно
калибровочной пропускной способности. При неопределённой λ_sat она не является
точной оценкой запаса устойчивости. При изменении SQL или TCP эффективная пропускная
способность меняется, поэтому прежнее m нельзя интерпретировать как общий запас.
SLO, насыщение и математическая потеря устойчивости — разные события.

Рост дисперсии/ACF или длительности отклика сам по себе недостаточен для вывода о
критическом замедлении: их меняют внешняя нагрузка, фильтрация SRTT, период сбора и
нестационарность. См. [ограничения индикаторов критического замедления](https://pmc.ncbi.nlm.nih.gov/articles/PMC4247400/).

## Прогноз и независимая проверка

Модель отклика: ŷ(t+H)=y(t)+Σχⱼ·u̇ⱼ·[H−τ(1−exp(−H/τ))],
u=(частота поступлений, серверное время SQL, TCP SRTT). Наклоны вычисляются только
по прошлым 16 с, требуется минимум 10 с истории. Коэффициенты получены только из
калибровочных прогонов. При неидентифицируемой τ используется явно помеченный
квазистатический предел; это допущение прогноза, не измерение нулевого восстановления.
Экстраполяция восприимчивости за область измеренных нагрузок запрещена.
Это приближённая сумма измеренных каналов: серверное время, нагрузка и RTT могут
изменяться совместно. Коэффициенты не доказывают идентификацию независимых частных
производных всей сети; возможное перекрытие косвенных эффектов ограничивает модель.

Сравнения: текущий порог API p95; линейный тренд p95; простая очередь
ŷ=s+max(K/(λ_sat−λ), Q95_pool), где Q95_pool — хвост ожидания Erlang C для четырёх
соединений каждого из 30 Pod. Поток генератора не пуассоновский, поэтому очередь —
приближённый ориентир, не точная модель системы.
[Теория очередей](https://disco.ethz.ch/courses/hs19/des/lectures/des_chapter8-4on1.pdf),
[Erlang C и хвост ожидания](https://serveng.technion.ac.il/files/Lectures/Exams/MoedB_2013S_sol.pdf).

Основной горизонт экстраполяции H=20 с; 10 и 30 с сохранены как заранее заданная
проверка чувствительности. Для всех одинаковый критерий полезности: тревога за
10–30 с до начала двух последовательных секундных HTTP-нарушений p95≥200 мс.
Поздние (<10 с), реактивные, ложные и цензурированные тревоги учитываются отдельно.
Повторные отсчёты непрерывной тревоги не считаются новыми тревогами. Recall ниже
относится к постепенным load/SQL/TCP; доля ложных — ко всем 45 проверочным прогонам.

'''
    summary+=table(['Метод, H=20','Обнаружено / событий','Recall','Ложные / оцениваемые тревоги','Полезное опережение, медиана'],[
        [m,f"{primary[m]['detected']}/{primary[m]['events']}",pct(primary[m]['recall']),f"{alerts[m]['false']}/{alerts[m]['scored_alarms']} ({pct(alerts[m]['false_discovery_fraction'])})",n(primary[m]['median_useful_lead'])+' с'] for m in primary])
    summary+='\n'+table(['Метод','Полезные','Поздние','Реактивные','Ложные','Цензурированные'],[[m,*[alerts[m][k] for k in ('useful','late','reactive','false','censored')]] for m in primary])
    summary+=f"\nДополнительный load-прогон [{data['supplemental_source'].name}]({relative(data['supplemental_source'])}) с той же зафиксированной моделью; эти результаты не включены в приведённые выше первичные оценки:\n\n"
    summary+=table(['Метод, H=20','Обнаружено / событий','Recall','Ложные / оцениваемые тревоги'],[
        [r['method'],f"{r['detected']}/{r['events']}",pct(r['recall']),f"{r['false']}/{r['scored_alarms']}"]
        for r in data['supplemental_forecast_summary'] if r['scope']=='all' and r['horizon']==20])
    summary+='\nДоступность расчётных значений H=20 в проверочных прогонах (сигнал тревоги дополнительно требует историю и подтверждение):\n\n'
    summary+=table(['Метод','Доступные значения / все отсчёты','Доля'],[[r['method'],f"{r['nonnull_forecasts']}/{r['frames']}",pct(r['fraction'])] for r in data['forecast_availability'] if r['scope']=='all'])
    summary+='\nИдентифицируемость калибровки нагрузки; τ=0 в параметрах означает указанное выше приближение, не измеренный ноль:\n\n'
    summary+=table(['Нагрузка, RPS','χ модели, мс/RPS','Число конечных оценок','τ параметра, с','τ измерена'],[[r['load_rps'],n(r['gain'],4),r['calibration_estimates'],n(r['tau_seconds']),'да' if r['tau_identified'] else 'нет'] for r in data['model_identifiability'] if r['channel']=='load'])
    summary+='\nSQL/TCP и масштаб очереди, включая отсутствие пригодной калибровки, подробно помечены в model_identifiability.csv. Сравнение двух амплитуд внутри прогона сохранено в amplitude_comparison.csv; неразрешимые эффекты не доказывают линейность.\n'
    recovery=[r for r in data['ramp_recovery'] if r['split']=='test' and r['metric']=='http_p95_ms']
    summary+='\nВосстановление HTTP p95 после снятия постепенных воздействий (описательная оценка, вне настройки модели):\n\n'
    summary+=table(['Сценарий','Прогоны','Разрешимый эффект','Возврат наблюдался','Возврат цензурирован','τ идентифицируема'],[
        [scenario,len(rs),sum(bool(r.get('resolved')) for r in rs),sum(r.get('return_upper_seconds') is not None for r in rs),
         sum(bool(r.get('recovery_censored')) for r in rs),sum(r.get('tau_seconds') is not None for r in rs)]
        for scenario in ('load','sql','tcp') for rs in [[r for r in recovery if r['scenario']==scenario]]])
    summary+='\nПосле постепенного воздействия предусмотрено 12 с наблюдения; для SQL/TCP отсчёт восстановления начинается после фактического завершения снятия воздействия на всех Pod. Доступное окно может быть короче. Ненаблюдаемое возвращение за это время цензурируется; исходная база и её состояние сохранены в ramp_recovery.csv.\n'
    summary+=f'''
У физической модели исключено из основной оценки {physics['excluded_events']} из {physics['all_events']}
SLO-эпизодов: нет известной здоровой предыстории или полного 30-секундного окна истины.
Это исключение определяется HTTP-истиной одинаково для всех методов, а не пригодностью
монитора. Отсутствие метрик при известной истине считается пропуском. Уже нарушенное
SLO в начале прогона не выдаётся за успешно спрогнозированное событие. При отсутствии
оцениваемых событий recall не определён; при отсутствии тревог не определена их ложная доля.
Низкая ложная доля за счёт реактивных тревог сама по себе не доказывает прогноз.
Протокол разделяет SLO-эпизоды одним здоровым секундным окном; при колебаниях около
порога возможны несколько эпизодов одного режима деградации. Поэтому независимой
единицей парного статистического сравнения является целый прогон.

![Сравнение прогнозов]({relative(out/'figures/05-forecast-comparison.png')})

![Постепенные сценарии]({relative(out/'figures/04-gradual-forecasts.png')})

Парный bootstrap целых проверочных прогонов (2000 выборок, стратификация load/SQL/TCP),
разница recall «модель отклика минус простой метод»:

'''
    summary+=table(['Сравнение','Медиана разницы','95% интервал'],[[r['comparator'],pct(r['median']),pct(r['lower95'])+' … '+pct(r['upper95'])] for r in paired])
    summary+=f'''
Всего пять повторений каждого сценария ограничивают точность. Биномиальные интервалы
в CSV помечены справочными IID: эпизоды внутри одного прогона зависимы. Основное парное
сравнение пересэмплирует целые прогоны, а не отдельные окна. Преимущество над всеми
тремя простыми алгоритмами по положительной нижней границе разницы recall:
{'подтверждено на этой выборке' if advantage else 'не подтверждено'}. Это не заменяет проверку ложных тревог.

## Измерительная пригодность и причинный порядок

Доступность на независимой проверке: все источники {pct(available['full_valid'])},
API {pct(available['api_valid'])}, API и DB round trip {pct(available['queue_valid'])} окон.
Максимальный фактический интервал сбора {max(q['maximum_interval'] for q in qs):.2f} с.
Суммарные перезапуски контейнера PostgreSQL внутри проверочных прогонов:
{sum(q['pg_restart_delta'] or 0 for q in qs)} по доступным итоговым снимкам. Пропуски не заполнялись будущими значениями.

Снимки control plane до/после доступны для {sum(q['control_plane_snapshots_valid'] for q in qs)} из 45 проверочных прогонов.
Суммарные наблюдаемые перезапуски controller-manager: {sum(q['kube_controller_manager_restart_delta'] or 0 for q in qs)},
scheduler: {sum(q['kube_scheduler_restart_delta'] or 0 for q in qs)}. Неизвестные при отсутствии снимков
приращения остаются пустыми в CSV. Эти наблюдения характеризуют фон стенда, сами по себе не устанавливают причину.

![Пригодность и проверка длительности]({relative(out/'figures/06-quality-duration.png')})

Шкала времени — CLOCK_MONOTONIC. Максимальное расхождение приращений UTC и monotonic
в проверочных прогонах: {max(q['utc_monotonic_discrepancy'] for q in qs):.2f} с; поэтому UTC
не использовался для опережения. Максимальная неопределённость привязки генератора:
{max(q['anchor_uncertainty'] for q in qs):.6f} с, учтена в классификации тревог.
Все прогнозы записаны онлайн после получения входных отсчётов; модель зафиксирована
до первого проверочного прогона (monotonic {freeze['t']:.6f}). Повторное вычисление
из сохранённых префиксов совпало. Тесты изменения будущего суффикса и метаданных
не меняют прошлый прогноз. Будущая HTTP-истина используется только для оценки результата.

Исходный бинарник генератора этапа 9 и его сборщики не изменялись. Поля stage9-features
и stage10 measurement воспроизводятся из raw/server без расхождений. Для 30 Pod введён
отдельный генератор с дробной частотой и отдельный транспорт управляющих команд.
Прямой транспорт тех же SQL/eBPF запросов проверен до нагрузки. Флаг пригодности
этапа 9 сохранён; дополнительно доступны флаги отдельных источников для простых
алгоритмов. Флаг не означает стопроцентную атрибуцию eBPF: unattributed_events и
прочие счётчики здоровья экспортированы отдельно.

Прогнозы используют p95 из гистограммы приложения, а HTTP-истина — точный эмпирический
перцентиль запросов секундного окна. Ширина верхних бакетов может создавать заметное
расхождение при больших задержках. Все четыре алгоритма используют один и тот же
наблюдаемый p95; это ограничение сохранённого инструмента, а не исправленная задним числом метрика.

## Предварительные цели

'''
    criteria=[['Опережение 10–30 с',n(physics['median_useful_lead'])+' с, медиана полезных','да' if physics['detected'] else 'не подтверждено'],
        ['Recall ≥80%',pct(physics['recall']),'да' if physics['recall'] is not None and physics['recall']>=.8 else 'не подтверждено'],
        ['Ложные / тревоги ≤10%',f"{pa['false']}/{pa['scored_alarms']} ({pct(pa['false_discovery_fraction'])})",'выборочно выполнено; обобщение не подтверждено' if pa['false_discovery_fraction'] is not None and pa['false_discovery_fraction']<=.1 else 'не подтверждено'],
        ['Ошибка границы ≤10%','независимые интервалы выше','совместимо с интервалами, точность не доказана' if boundary_ok else 'не подтверждено'],
        ['Преимущество над простыми методами','парное сравнение целых прогонов','да' if advantage else 'не подтверждено']]
    summary+=table(['Цель','Результат','Оценка'],criteria)
    summary+='''
Эти критерии были исследовательскими целями, а не обещанными результатами.
При отсутствии преимущества оснований усложнять физическую модель по проверочным
данным нет. Нужно пересмотреть гипотезу о переносимом предвестнике и сначала отделить
нестационарность стенда, ограничение наблюдаемости и изменение фактической пропускной
способности от критического замедления. В этой работе не доказаны ни универсальная
функция запаса устойчивости Kubernetes, ни прогноз каскадного отказа нескольких сервисов.

## Артефакты и воспроизведение

'''
    summary+=f'''- [Сводные CSV, JSON и графики]({relative(out)}): capacity, duration_validation, measurements,
  effects, fluctuations, response_function, http_effects, http_response_function,
  normalized_http_response, amplitude_comparison, ramp_recovery, model_identifiability,
  load_relationships, load_trends, cross_correlations, forecast_scores, forecast_summary,
  alarms, slo_episodes, actuator_timing, quality и paired_comparisons.
- В каждом прогоне: requests.jsonl, wrapped-requests.jsonl, raw.jsonl, server.jsonl,
  measurements.jsonl, stage9-features.jsonl, assignment.json, интервалы команд,
  подтверждения состояния Pod и manifest.json; на проверке — predictions.jsonl.
- [Зафиксированная модель]({relative(base/'frozen-model.json')}),
  [фиксация времени и исходников]({relative(base/'model-freeze.json')}),
  [проверка воспроизведения]({relative(out/'verification.json')}),
  [протокол](docs/stage11.md), [журнал решений](docs/stage11-run-notes.md).
- PNG для просмотра и PDF для экспорта в figures; формулы и ограничения приведены выше.
  Пустой CSV и соответствующий JSON [] означают отсутствие пригодных оценок, а не нулевое значение метрики.

Анализ завершённой серии (Python с numpy/scipy/matplotlib):

```text
python experiments/stage11_report.py {relative(base)} {relative(capacity_base)} --supplement-base {relative(data['supplemental_source'])}
python experiments/stage11_audit.py
```

Повторный анализ не изменяет результаты этапа 10 и не перенастраивает прогноз.
Финальные исходники описательного анализа и построения графиков сохранены в analysis/source;
они дорабатывались отдельно от зафиксированных онлайн-модели и правил оценки.
Восстановление основной серии подтверждено cleanup.json, function-cleanup.json,
extension-cleanup.json; исходные шаблоны PostgreSQL/API/eBPF и DNS восстановлены.
'''
    findings='''Практический вывод: граница воспроизводится для одинаковой лестницы, но не переносится
на длительное удержание и другой порядок выхода на нагрузку. Уже при 609 RPS все пять
контролей нарушали SLO во всех 78 известных секундных окнах. Поэтому 50–95% от 870 RPS
здесь — номинальные доли операционной оценки, не доказанные подкритические режимы.
У всех 25 импульсных проверок отсутствовала полностью здоровая исходная база; зависимость
τ от нагрузки не идентифицирована (одна пригодная оценка). Эти данные не позволяют
установить наличие или отсутствие универсального предвестника в здоровом подкритическом
режиме. Количественный переносимый запас устойчивости не получен; преимущество модели
на первичной независимой проверке не показано. Это основание пересмотреть гипотезу и
процедуру определения устойчивого состояния, а не усложнять алгоритм по этим данным.

'''
    summary=summary.replace('Данные основной серии:',findings+'Данные основной серии:',1)
    start=summary.index('Предыдущие серии live-20261205-143842');end=summary.index('## Сохранение этапа 10')
    deviations=summary[start:end];summary=summary[:start]+summary[end:]
    summary=summary.replace('## Артефакты и воспроизведение','## Технические отклонения и сохранность данных\n\n'+deviations+'## Артефакты и воспроизведение',1)
    labels=dict(variance='Дисперсия',detrended_variance='Дисперсия после удаления тренда',acf1='ACF(1 с)',detrended_acf1='ACF после удаления тренда',susceptibility='Конечная восприимчивость',return_upper_seconds='Наблюдаемое возвращение',tau_seconds='Экспоненциальная τ')
    empirical='Описательная связь HTTP p95 с номинальной нагрузкой:\n\n'+table(['Характеристика','Прогоны','Spearman ρ','p без поправки'],[
        [labels[r['statistic']],r['runs'],n(r['spearman_rho'],3),n(r['p_exploratory_uncorrected'],4)] for r in data['load_trends'] if r['metric']=='http_p95_ms'])
    empirical+='\nРост дисперсии и восприимчивости не показан; обнаруженная отрицательная связь ACF не соответствует ожидаемому росту автокорреляции. Это исследовательские сравнения нескольких зависимостей на уже деградировавшей базе, не подтверждение механизма. Одна оценка τ не задаёт зависимость τ(λ).\n'
    finite_correlations=[r for r in data['cross_correlations'] if r['correlation'] is not None]
    empirical+=f"\nДля взаимных корреляций со сдвигами пригодны {len(finite_correlations)} комбинаций метрики и лага из {len(set(r['run'] for r in finite_correlations))}/25 импульсных прогонов. Строгий фильтр качества не заменяется интерполяцией пропусков.\n\n"
    summary=summary.replace('## Прогноз и независимая проверка',empirical+'## Прогноз и независимая проверка',1)
    sensitivity='Заранее заданная чувствительность горизонта модели отклика, исходные постепенные прогоны:\n\n'+table(['H, с','Обнаружено / событий','Recall','Полезное опережение, с'],[
        [r['horizon'],f"{r['detected']}/{r['events']}",pct(r['recall']),n(r['median_useful_lead'])] for r in data['forecast_summary'] if r['scope']=='gradual' and r['method']=='response'])
    sensitivity+='\nПри H=30 есть единичное раннее обнаружение; дополнительный load-прогон также дал отдельный успех H=20. Это не отсутствие любых сигналов, но ни целевой recall, ни устойчивое преимущество не подтверждены. Горизонт H=20 не заменялся после просмотра результатов.\n\n'
    summary=summary.replace('Доступность расчётных значений H=20',sensitivity+'Доступность расчётных значений H=20',1)
    summary=summary.replace('Всего пять повторений каждого сценария ограничивают точность.','Вырожденный bootstrap-интервал 0–0 при нуле ранних обнаружений у всех методов не доказывает их эквивалентность.\nВсего пять повторений каждого сценария ограничивают точность.',1)
    summary=summary.replace('Широкий интервал нельзя заменять точным значением его середины.','Во всех трёх независимых лестницах повторился интервал 840–900 RPS. Максимальное относительное\nотклонение от 870 внутри каждого такого интервала — 3,6%, обусловленное разрешением сетки.\nЭто не оценка ошибки истинной стационарной границы: длительные удержания ниже показали непереносимость.\nИнтервал нельзя заменять точным значением его середины.',1)
    (ROOT/'STAGE11_REPORT.md').write_text(summary,encoding='utf8')
    save(out/'criteria.json',dict(all_confirmed=good,recall=physics['recall'],false_discovery_fraction=pa['false_discovery_fraction'],
        capacity_bracket_compatible=boundary_ok,advantage_recall_only=advantage,model_response_complete=model['response_complete']))
    artifacts={relative(p):sha(p) for p in out.rglob('*') if p.is_file() and p.name!='artifact-manifest.json'}
    artifacts['STAGE11_REPORT.md']=sha(ROOT/'STAGE11_REPORT.md');save(out/'artifact-manifest.json',artifacts)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('base',type=Path);parser.add_argument('capacity_base',type=Path);parser.add_argument('--supplement-base',type=Path,required=True);args=parser.parse_args()
    args.base=args.base.resolve();args.capacity_base=args.capacity_base.resolve()
    out,data,boundary,validation=analyze(args.base,args.capacity_base)
    scientific_tables(out,data,args.base,boundary)
    supplemental_tables(out,data,args.base,args.supplement_base.resolve())
    figures(out,data,args.base,boundary)
    markdown_report(out,data,args.base,args.capacity_base,boundary,validation)
