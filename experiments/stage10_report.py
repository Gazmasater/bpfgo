"""Verify sealed stage10 artifacts and render descriptive scientific results."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics as st

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from scipy.stats import beta

from stage10_analysis import read,rows,baseline,pulses,plateau,calibrate,describe_case,diagnostic_score,prediction_score,monotonic_origin
from stage10_features import measurement,KEYS
from stage10_diagnose import BlindMonitor,CAUSE_KEYS,CAUSES
from overload_live import Ramp,ROOT
from stage10_scoring import prediction_score

LABELS={'acquire_ms':'Pool acquisition','server_ms':'Server SQL execution','rtt_ms':'TCP SRTT','roundtrip_ms':'DB round trip','api_mean_ms':'API mean','api_p95_ms':'API p95'}
COLORS={'control':'#768295','pool':'#246bc7','sql':'#e17b24','tcp':'#168a76'}

def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def save(path,value): path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')
def csvsave(path,data):
    if not data: return
    keys=list(dict.fromkeys(k for row in data for k in row))
    with path.open('w',newline='',encoding='utf8') as out:
        writer=csv.DictWriter(out,fieldnames=keys); writer.writeheader(); writer.writerows(data)

def interval(success,total):
    return [float(beta.ppf(.025,success,total-success+1)) if success else 0.,float(beta.ppf(.975,success+1,total-success)) if success<total else 1.]

def boot(values,rng,n=2000):
    if not values: return None,None,None
    samples=rng.choice(values,(n,len(values)),replace=True)
    lo,hi=np.quantile(np.median(samples,axis=1),[.025,.975])
    return float(np.median(values)),float(lo),float(hi)

def verify(base,plan):
    provenance=read(base/'provenance.json'); issues=[]
    if sha(base/'stage10-plan.json')!=provenance['plan_sha256']: issues.append('plan hash mismatch')
    for path,expected in provenance['source_sha256'].items():
        if sha(base/'source'/path)!=expected: issues.append('archived source mismatch: '+path)
    if not read(base/'cleanup.json')['ok'] or not read(base/'function-cleanup.json')['ok'] or not read(base/'extension-cleanup.json')['ok']: issues.append('cleanup failed')
    model=read(base/'frozen-model.json'); freeze=read(base/'model-freeze.json')
    amendment=read(base/'scoring-freeze.json')
    if amendment['t']>=freeze['t']: issues.append('scoring amendment was not frozen before held-out phase')
    for path,expected in amendment['source_sha256'].items():
        if sha(base/'scoring-source'/path)!=expected: issues.append('scoring source mismatch: '+path)
    if sha(base/'frozen-model.json')!=freeze['sha256']: issues.append('model hash mismatch')
    if calibrate(base)!=model: issues.append('calibration replay mismatch')
    if set(freeze['completed'])!=set(model['calibration_runs']): issues.append('model freeze split mismatch')
    cases=[]; uids=set()
    for name in read(base/'completed.json'):
        path=base/name; assignment=read(path/'assignment.json')
        for file,expected in read(path/'manifest.json').items():
            if sha(path/file)!=expected: issues.append(name+' file mismatch: '+file)
        targets=read(path/'targets.json'); current={t['pod_uid'] for t in targets}
        if uids&current: issues.append(name+' reused API UID')
        uids |= current
        after={p['metadata']['uid'] for p in read(path/'pods-after.json')['items'] if not p['metadata'].get('deletionTimestamp')}
        if after!=current: issues.append(name+' API replacement during case')
        raw=rows(path/'raw.jsonl'); old=rows(path/'stage9-features.jsonl'); data=rows(path/'measurements.jsonl'); server=rows(path/'server.jsonl')
        if len(raw)!=len(data)+1 or len(data)!=len(old): issues.append(name+' raw/feature length mismatch'); continue
        sampler=Ramp.__new__(Ramp); sampler.targets=targets; sampler.experiment_plan=plan
        sampler.pg_uid=old[0]['pods'][0]['dependency_uid']; sampler.node_uid=old[0]['pods'][0]['node_uid']
        if len(server)!=len(raw): issues.append(name+' server sample length mismatch')
        for prev,cur,legacy,actual,s0,s1 in zip(raw,raw[1:],old,data,server,server[1:]):
            regenerated=sampler.features(prev,cur,legacy['sequence'])
            if regenerated!=legacy or measurement(prev,cur,regenerated,(s0,s1))!=actual: issues.append(name+' feature replay mismatch'); break
        if assignment['split']=='test':
            predictions=rows(path/'predictions.jsonl'); monitor=BlindMonitor(model,plan)
            if len(predictions)!=len(data): issues.append(name+' prediction length mismatch')
            for f,p in zip(data,predictions):
                emitted={k:v for k,v in p.items() if k not in ('emitted_t','emitted_utc')}
                if emitted!=monitor.step(f): issues.append(name+' prediction replay mismatch'); break
                if p['emitted_t']<freeze['t'] or p['emitted_t']<f['t']: issues.append(name+' prediction precedes model/input')
        req=rows(path/'requests.jsonl')
        from datetime import datetime
        epoch=lambda s:datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
        discrepancy=[abs((epoch(r['completed_utc'])-epoch(req[0]['completed_utc']))-(r['elapsed_seconds']-req[0]['elapsed_seconds'])) for r in req]
        case=dict(run=name,**assignment,windows=len(data),reliable=sum(r['reliable'] for r in data),
                  requests=len(req),http503=sum(r.get('status')==503 for r in req),client_errors=sum(bool(r.get('error')) for r in req),
                  clock_max_discrepancy_seconds=max(discrepancy,default=0),
                  max_scrape_seconds=max(r['scrape_seconds'] for r in raw),
                  health_delta={k:raw[-1]['ebpf']['health'][k]-raw[0]['ebpf']['health'][k] for k in raw[0]['ebpf']['health']})
        # Wall-clock drift is reported, not used as a time coordinate. The
        # unchanged stage9 driver is aligned by an independent monotonic anchor.
        wrapped=rows(path/'wrapped-requests.jsonl')
        case['monotonic_anchor']=monotonic_origin(wrapped)
        if case['monotonic_anchor']['uncertainty']>plan['maximum_anchor_uncertainty_seconds']: issues.append(name+' monotonic anchor uncertainty exceeds plan')
        if case['monotonic_anchor']['driver_sha256']!=provenance['driver_sha256']: issues.append(name+' stage9 binary changed')
        if ''.join(r['line']+'\n' for r in wrapped if r['kind']=='request')!=(path/'requests.jsonl').read_text(): issues.append(name+' wrapper altered original requests')
        cases.append(case)
    counts={split:{s:sum(c['split']==split and c['scenario']==s for c in cases) for s in plan['scenarios']} for split in ('calibration','test')}
    for split,n in [('calibration',plan['calibration_repeats']),('test',plan['test_repeats'])]:
        if any(v!=n for v in counts[split].values()): issues.append('incorrect number of '+split+' cases')
    return dict(ok=not issues,issues=issues,cases=cases,counts=counts,source_files=len(provenance['source_sha256']),model_sha256=freeze['sha256'])

def render(base):
    plan=read(base/'stage10-plan.json'); model=read(base/'frozen-model.json'); out=base/'analysis'; out.mkdir(exist_ok=True)
    audit=verify(base,plan); save(out/'verification.json',audit)
    if not audit['ok']: raise RuntimeError(audit['issues'])
    paths=[base/c['run'] for c in audit['cases'] if c['split']=='test']
    effects=[]; cross=[]; diagnostics=[]; forecasts=[]; truth=[]; curves=[]; matched=[]
    for path in paths:
        e,c=describe_case(path,plan,model); effects+=e; cross+=c
        diagnostics+=diagnostic_score(path)
        f,observed=prediction_score(path,plan); forecasts+=f; truth += [dict(run=path.name,**x) for x in observed]
        pred={p['sequence']:p for p in rows(path/'predictions.jsonl')}
        # Fixed, scenario-independent common symptom band, not selected by
        # whether a diagnostic answer happens to be correct.
        for i,w in enumerate(observed,1):
            if w['p95_ms'] is not None and 200<=w['p95_ms']<=400 and i in pred:
                for method in ('threshold','response'):
                    a=read(path/'assignment.json'); answer=pred[i][method+'_cause']
                    matched.append(dict(run=path.name,scenario=a['scenario'],sequence=i,p95_ms=w['p95_ms'],method=method,predicted=answer,correct=answer==a['scenario']))
        data=rows(path/'measurements.jsonl'); b=baseline(data,plan['baseline_windows']); assignment=read(path/'assignment.json')
        for on,off in pulses(path):
            for r in data:
                lag=r['t']-on['applied']
                if not r['reliable'] or not -5<=lag<=off['completed']-on['applied']+plan['recovery_seconds']: continue
                for k in KEYS: curves.append(dict(run=path.name,**assignment,pulse=on['pulse'],amplitude_ms=on['amplitude_ms'],metric=k,t=lag,removal=off['completed']-on['applied'],value=r['values'][k],baseline=b[k],response=(r['values'][k]-b[k])/on['amplitude_ms']))
    for file,data in [('effects',effects),('cross_correlations',cross),('diagnosis',diagnostics),('prediction',forecasts),('request_window_truth',truth),('response_function',curves),('quality',audit['cases']),('matched_symptoms',matched)]:
        csvsave(out/(file+'.csv'),data); save(out/(file+'.json'),data)
    rng=np.random.default_rng(plan['seed'])
    summary=[]
    for cause in plan['scenarios']:
        for amplitude in plan['amplitudes_ms']:
            for key in KEYS:
                group=[e for e in effects if e['scenario']==cause and e['amplitude_ms']==amplitude and e['metric']==key]
                center,lo,hi=boot([e['chi'] for e in group if e['chi'] is not None],rng,plan['bootstrap_repeats'])
                summary.append(dict(scenario=cause,amplitude_ms=amplitude,metric=key,chi_median=center,ci_low=lo,ci_high=hi,
                                    plateau_median=st.median(e['plateau'] for e in group if e['plateau'] is not None) if any(e['plateau'] is not None for e in group) else None,
                                    recovery_median=st.median([e['relaxation_seconds'] for e in group if e['relaxation_seconds'] is not None]) if any(e['relaxation_seconds'] is not None for e in group) else None,
                                    recovery_censored=sum(e['recovery_censored'] for e in group)))
    csvsave(out/'susceptibility_summary.csv',summary)
    # Local slopes preserve the dependence on finite forcing magnitude.
    local=[]
    for path in paths:
        for key in KEYS:
            es=sorted((e for e in effects if e['run']==path.name and e['metric']==key),key=lambda e:e['amplitude_ms'])
            for a,b in zip(es,es[1:]):
                if a['effect'] is None or b['effect'] is None: continue
                local.append(dict(run=path.name,scenario=a['scenario'],metric=key,f_low=a['amplitude_ms'],f_high=b['amplitude_ms'],chi_local=(b['effect']-a['effect'])/(b['amplitude_ms']-a['amplitude_ms'])))
    csvsave(out/'local_susceptibility.csv',local)
    pool_theory=[dict(run=e['run'],amplitude_ms=e['amplitude_ms'],measured_wait_ms=e['effect'],predicted_wait_ms=e['amplitude_ms']**2/(2*487),residual_ms=e['effect']-e['amplitude_ms']**2/(2*487)) for e in effects if e['scenario']=='pool' and e['metric']=='acquire_ms' and e['effect'] is not None]
    csvsave(out/'pool_theory.csv',pool_theory)
    accuracies={}
    prediction_totals={}
    for method in ('threshold','response'):
        selected=[d for d in diagnostics if d['method']==method]; correct=sum(d['correct'] for d in selected)
        accuracies[method]=dict(correct=correct,total=len(selected),accuracy=correct/len(selected),exact_binomial_95=interval(correct,len(selected)),window_correct=sum(d['window_correct'] for d in selected),window_total=sum(d['plateau_windows'] for d in selected))
        fs=[f for f in forecasts if f['method']==method]; leads=[v for f in fs for v in f['lead_seconds']]
        normal=sum(f['normal_seconds'] for f in fs); false=sum(f['false_early_alarms'] for f in fs)
        prediction_totals[method]=dict(events=sum(f['onsets'] for f in fs),predicted=sum(f['predicted_onsets'] for f in fs),false_early_alarms=false,
            false_per_normal_hour=false/normal*3600 if normal else None,normal_hours=normal/3600,lead_seconds=leads,
            reactive=sum(f['reactive_alarms'] for f in fs),unscored=sum(f['unscored_alarms'] for f in fs),
            known_events=sum(f['known_onsets'] for f in fs),censored_events=sum(f['censored_onsets'] for f in fs),
            control_alarm_episodes=sum(f['alarm_episodes'] for f in fs if f['scenario']=='control'))
    matrix=np.array([[model['gains'][c][CAUSE_KEYS.index(k)] for c in CAUSES] for k in CAUSE_KEYS])
    singular=np.linalg.svd(matrix,compute_uv=False)
    result=dict(accuracy=accuracies,prediction=prediction_totals,response_matrix=matrix.tolist(),response_matrix_rows=list(CAUSE_KEYS),response_matrix_columns=list(CAUSES),singular_values=singular.tolist(),condition=float(singular[0]/singular[-1]),quality=audit['counts'])
    save(out/'summary.json',result)
    plt.rcParams.update({'font.size':10,'axes.spines.top':False,'axes.spines.right':False,'figure.dpi':130})
    def finish(fig,name):
        fig.tight_layout(); fig.savefig(out/(name+'.png'),bbox_inches='tight'); fig.savefig(out/(name+'.pdf'),bbox_inches='tight'); plt.close(fig)
    def heldout_gain(c,k):
        values=[e['chi'] for e in effects if e['scenario']==c and e['metric']==k and e['chi'] is not None]
        return st.median(values) if values else np.nan
    heldout_matrix=np.array([[heldout_gain(c,k) for c in CAUSES] for k in CAUSE_KEYS])
    fig,axes=plt.subplots(1,2,figsize=(10,4))
    for ax,values,title in zip(axes,(matrix,heldout_matrix),('Calibration','Held-out')):
        ax.imshow(values,cmap='viridis',vmin=0,vmax=max(matrix.max(),np.nanmax(heldout_matrix)))
        for (i,j),v in np.ndenumerate(values): ax.text(j,i,f'{v:.3f}',ha='center',va='center',color='white' if v<.5 else 'black')
        ax.set(xticks=range(3),xticklabels=CAUSES,yticks=range(4),yticklabels=[LABELS[k] for k in CAUSE_KEYS],title=title+' finite response (ms/ms)')
    finish(fig,'response_matrix')
    fig,axes=plt.subplots(2,3,figsize=(13,7))
    for ax,key in zip(axes.flat,KEYS):
        for cause in plan['scenarios']:
            g=[s for s in summary if s['scenario']==cause and s['metric']==key]
            numeric=lambda name:np.array([s[name] if s[name] is not None else np.nan for s in g])
            x=np.array([s['amplitude_ms'] for s in g]); y=numeric('chi_median')*x
            lo=numeric('ci_low')*x; hi=numeric('ci_high')*x
            ax.errorbar(x,y,yerr=[np.maximum(0,y-lo),np.maximum(0,hi-y)],label='control (zero forcing)' if cause=='control' else cause,color=COLORS[cause],marker='o',capsize=3)
        ax.set(title=LABELS[key],xlabel='Nominal amplitude (ms)',ylabel='Change from baseline (ms)'); ax.grid(alpha=.2)
    axes[0,0].legend(); fig.suptitle('Held-out response; median and run bootstrap 95% interval\nControl: zero applied forcing, labels identify sham intervals',y=1.04)
    finish(fig,'dose_response')
    fig,axes=plt.subplots(3,3,figsize=(13,10))
    for row,cause in enumerate(CAUSES):
        for col,key in enumerate(('acquire_ms','server_ms','rtt_ms')):
            ax=axes[row,col]
            for amplitude in plan['amplitudes_ms']:
                selected=[c for c in curves if c['scenario']==cause and c['metric']==key and c['amplitude_ms']==amplitude]
                bins={}
                for c in selected: bins.setdefault(round(c['t']),[]).append(c['response'])
                ts=sorted(bins); ax.plot(ts,[np.median(bins[t]) for t in ts],label=str(amplitude)+' ms')
            ax.axvline(0,color='black',lw=.8); ax.axvline(plan['pulse_seconds'],color='black',ls=':',lw=.8)
            ax.set(title=cause+' → '+LABELS[key],xlabel='Time since application acknowledged (s)',ylabel='Response / forcing (ms/ms)'); ax.grid(alpha=.2)
    axes[0,0].legend(); fig.suptitle('Observed step response; dotted removal is nominal, exact times are in CSV',y=1.01); finish(fig,'step_response')
    labels=list(plan['scenarios'])+['unknown','unavailable','pending']
    fig,axes=plt.subplots(1,2,figsize=(12,4))
    for ax,method in zip(axes,('threshold','response')):
        table=np.zeros((4,len(labels)),dtype=int)
        for d in diagnostics:
            if d['method']==method: table[plan['scenarios'].index(d['scenario']),labels.index(d['predicted'])]+=1
        ax.imshow(table,cmap='Blues',vmin=0,vmax=5)
        for (i,j),v in np.ndenumerate(table): ax.text(j,i,str(v),ha='center',va='center',color='white' if v>=3 else 'black')
        ax.set(xticks=range(len(labels)),xticklabels=labels,yticks=range(4),yticklabels=plan['scenarios'],title=method,xlabel='Blind diagnosis',ylabel='Held-out intervention'); ax.tick_params(axis='x',rotation=35)
    finish(fig,'diagnosis')
    fig,axes=plt.subplots(1,3,figsize=(13,4))
    for ax,key in zip(axes,('acquire_ms','server_ms','rtt_ms')):
        for cause in CAUSES:
            group=[c for c in cross if c['scenario']==cause and c['metric']==key and c['correlation'] is not None]
            lags=sorted(set(c['lag_windows'] for c in group))
            ax.plot(lags,[st.median(c['correlation'] for c in group if c['lag_windows']==lag) for lag in lags],marker='o',color=COLORS[cause],label=cause)
        ax.set(title=LABELS[key]+' vs API change',xlabel='Lag (sample windows); positive leads API',ylabel='Correlation of first differences',ylim=(-1,1)); ax.grid(alpha=.2)
    axes[0].legend(); finish(fig,'cross_correlation')
    fig,axes=plt.subplots(2,3,figsize=(13,7))
    for col,key in enumerate(('acquire_ms','server_ms','rtt_ms')):
        for cause in CAUSES:
            for row,field in [(0,'variance'),(1,'acf_lag1')]:
                group=[e for e in effects if e['scenario']==cause and e['metric']==key and e[field] is not None]
                x=[];y=[]
                for amplitude in plan['amplitudes_ms']:
                    v=[e[field] for e in group if e['amplitude_ms']==amplitude]
                    if v: x.append(amplitude);y.append(st.median(v))
                axes[row,col].plot(x,y,marker='o',color=COLORS[cause],label=cause)
        axes[0,col].set(title=LABELS[key],xlabel='Forcing (ms)',ylabel='Plateau variance (ms²)')
        if max(abs(v) for v in axes[0,col].get_ylim())>.01:
            axes[0,col].set_yscale('symlog',linthresh=.01)
        else:
            axes[0,col].ticklabel_format(axis='y',style='sci',scilimits=(0,0))
        axes[0,col].set_ylim(bottom=0)
        axes[1,col].set(xlabel='Forcing (ms)',ylabel='Plateau ACF(1)',ylim=(-1,1))
    axes[0,0].legend(); fig.suptitle('Short plateau segments: descriptive variability, not critical slowing evidence',y=1.01); finish(fig,'fluctuations')
    fig,ax=plt.subplots(figsize=(11,4))
    for i,cause in enumerate(CAUSES):
        for j,key in enumerate(('acquire_ms','server_ms','rtt_ms')):
            group=[e for e in effects if e['scenario']==cause and e['metric']==key]
            ys=[e['relaxation_seconds'] for e in group if e['relaxation_seconds'] is not None]
            x=i*4+j
            if ys: ax.scatter([x]*len(ys),ys,alpha=.6,color=COLORS[cause])
            censored=sum(e['recovery_censored'] for e in group)
            if censored: ax.text(x,plan['recovery_seconds'],f'{censored} censored',ha='center',fontsize=8,rotation=90)
    short_labels={'acquire_ms':'Pool wait','server_ms':'SQL time','rtt_ms':'SRTT'}
    ax.set(xticks=[i*4+j for i in range(3) for j in range(3)],xticklabels=[c+'\n'+short_labels[k] for c in CAUSES for k in ('acquire_ms','server_ms','rtt_ms')],ylabel='Confirmed return time (s)',title='Return into noise / 10% response band; two full consecutive windows\nIncludes unexcited metrics: return time is not an intrinsic relaxation constant')
    finish(fig,'relaxation')
    # Show each held-out request-level truth and online alarms; reader can inspect
    # false warnings rather than relying only on an aggregate success percentage.
    fig,axes=plt.subplots(5,4,figsize=(16,14))
    for ax,path in zip(axes.flat,paths):
        assignment=read(path/'assignment.json'); obs=[x for x in truth if x['run']==path.name]; t0=obs[0]['start']
        ax.plot([x['t']-t0 for x in obs],[x['p95_ms'] for x in obs],color='#27364a',lw=1)
        ax.axhline(plan['degradation_p95_ms'],color='grey',ls=':',lw=.8)
        pred=rows(path/'predictions.jsonl')
        for method,color,level in [('threshold','#ce6028',30),('response','#2e6dba',60)]:
            xs=[p['emitted_t']-t0 for p in pred if p[method+'_alarm']]
            ax.scatter(xs,[level]*len(xs),marker='|',s=30,color=color,label=method)
        ax.set(title=path.name+' / '+assignment['scenario'],xlabel='Time (s)',ylabel='Request p95 (ms)')
    axes[0,0].legend(fontsize=8); fig.suptitle('Independent API latency truth and online alarms (orange threshold / blue response)',y=1.005); finish(fig,'forecast_audit')
    save(out/'artifacts.json',{p.name:sha(p) for p in out.iterdir() if p.is_file() and p.name!='artifacts.json'})
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('directory',type=Path); args=parser.parse_args(); render(args.directory.resolve())
