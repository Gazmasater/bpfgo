"""Predeclared estimators; descriptive repeated-run inference, not causal proof.

Calibration is the sole labelled input to parameter estimation. Test predictions
are emitted during acquisition. Retrospective outcome labels only score them.
"""
import json
import math
import statistics as st
from stage10_diagnose import CAUSE_KEYS, CAUSES, norm

def read(path): return json.loads(path.read_text())
def rows(path): return [json.loads(s) for s in path.read_text().splitlines() if s]
def mean(v): return st.mean(v) if v else None
def median(v): return st.median(v) if v else None
def variance(v): return st.variance(v) if len(v)>1 else None

def monotonic_origin(records):
    """Unchanged driver start O: before_exec + delay <= O <= receipt - elapsed.

    The wrapper timestamps pipe receipt after the driver captured completion.
    Its launch bound is captured before spawning, plus the driver's mandatory
    start-delay. Intersect these causal bounds; no UTC or API instrumentation.
    """
    starts=[r for r in records if r['kind']=='clock_start']
    if len(starts)!=1 or starts[0]['clock']!='CLOCK_MONOTONIC': raise ValueError('invalid clock anchor header')
    lo=starts[0]['earliest_start_ns']/1e9; upper=[]
    for r in records:
        if r['kind']!='request': continue
        sample=json.loads(r['line'])
        upper.append(r['received_monotonic_ns']/1e9-sample['elapsed_seconds'])
    if not upper: raise ValueError('no independent monotonic timestamp anchors')
    hi=min(upper)
    if hi<lo-1e-6: raise ValueError('wrapper/driver monotonic clocks disagree')
    return dict(origin=(lo+hi)/2,lower=lo,upper=hi,uncertainty=max(1e-6,(hi-lo)/2),anchors=len(upper),driver_sha256=starts[0]['driver_sha256'])

def corr(a,b):
    if len(a)<4: return None
    ma,mb=st.mean(a),st.mean(b)
    denominator=math.sqrt(sum((x-ma)**2 for x in a)*sum((y-mb)**2 for y in b))
    return sum((x-ma)*(y-mb) for x,y in zip(a,b))/denominator if denominator>1e-12 else None

def baseline(data,n):
    selected=[r['values'] for r in data if r['reliable']][:n]
    if len(selected)<n: raise ValueError('insufficient baseline')
    return {k:st.median(r[k] for r in selected) for k in selected[0]}

def pulses(directory):
    events=rows(directory/'interventions.jsonl')
    return [(e,next(x for x in events if x['event']=='remove' and x['pulse']==e['pulse'])) for e in events if e['event']=='apply']

def plateau(data,on,off):
    after=(on['applied']+off['started'])/2
    return [r for r in data if r['reliable'] and r['t']-r['seconds']>=after and r['t']<=off['started']]

def calibrate(base):
    plan=read(base/'stage10-plan.json'); completed=read(base/'completed.json')
    cases=[base/name for name in completed if read(base/name/'assignment.json')['split']=='calibration']
    expected=plan['calibration_repeats']*len(plan['scenarios'])
    if len(cases)!=expected: raise ValueError('calibration incomplete')
    noise={k:[] for k in CAUSE_KEYS}; gains={c:[] for c in CAUSES}; api_gain={c:[] for c in CAUSES}
    for path in cases:
        assignment=read(path/'assignment.json'); data=rows(path/'measurements.jsonl'); b=baseline(data,plan['baseline_windows'])
        normal=[r for r in data if r['reliable']][:plan['baseline_windows']]
        for k in CAUSE_KEYS: noise[k]+=[abs(r['values'][k]-b[k]) for r in normal]
        if assignment['scenario'] not in CAUSES: continue
        for on,off in pulses(path):
            selected=plateau(data,on,off)
            if len(selected)<2: raise ValueError('too few calibration plateau windows')
            gains[assignment['scenario']].append([max(0,st.mean(r['values'][k] for r in selected)-b[k])/on['amplitude_ms'] for k in CAUSE_KEYS])
            api_gain[assignment['scenario']].append(max(0,st.mean(r['values']['api_p95_ms'] for r in selected)-b['api_p95_ms'])/on['amplitude_ms'])
    scale=[max(plan['minimum_effect_ms'].get(k,5),6*1.4826*st.median(noise[k])) for k in CAUSE_KEYS]
    gain={c:[st.median(g[i] for g in gains[c]) for i in range(len(CAUSE_KEYS))] for c in CAUSES}
    directions={}
    for c in CAUSES:
        vector=[v/s for v,s in zip(gain[c],scale)]; length=norm(vector)
        if length<=0: raise ValueError('no measured response for '+c)
        directions[c]=[v/length for v in vector]
    return dict(calibration_runs=[p.name for p in cases],noise_scale=scale,gains=gain,directions=directions,api_gain={c:st.median(v) for c,v in api_gain.items()},
                method='median finite-difference response directions; noise-normalized nonnegative projection',features=list(CAUSE_KEYS))

def describe_case(path,plan,model):
    assignment=read(path/'assignment.json'); data=rows(path/'measurements.jsonl')
    b=baseline(data,plan['baseline_windows']); output=[]
    for index,(on,off) in enumerate(pulses(path)):
        selected=plateau(data,on,off)
        next_time=pulses(path)[index+1][0]['started'] if index+1<len(pulses(path)) else float('inf')
        recovery=[r for r in data if r['reliable'] and r['t']-r['seconds']>=off['completed'] and r['t']<next_time]
        adjacent=[(a,z) for a,z in zip(selected,selected[1:]) if z['sequence']==a['sequence']+1]
        for key in b:
            ys=[r['values'][key] for r in selected]; level=mean(ys)
            delta=None if level is None else level-b[key]
            floor=model['noise_scale'][CAUSE_KEYS.index(key)] if key in CAUSE_KEYS else 5
            band=max(floor,abs(delta or 0)*plan['relaxation_band_fraction'])
            relaxation=None; streak=0; last_sequence=None
            for r in recovery:
                if last_sequence is not None and r['sequence']!=last_sequence+1: streak=0
                streak=streak+1 if abs(r['values'][key]-b[key])<=band else 0
                last_sequence=r['sequence']
                if streak==2: relaxation=r['t']-off['completed']; break
            output.append(dict(run=path.name,**assignment,pulse=on['pulse'],amplitude_ms=on['amplitude_ms'],metric=key,
                baseline=b[key],plateau=level,effect=delta,chi=None if delta is None else delta/on['amplitude_ms'],
                samples=len(ys),variance=variance(ys),
                acf_lag1=corr([a['values'][key] for a,z in adjacent],[z['values'][key] for a,z in adjacent]),
                recovery_band=band,relaxation_seconds=relaxation,recovery_censored=relaxation is None,
                recovery_observed_seconds=max([r['t']-off['completed'] for r in recovery],default=0)))
    cross=[]
    for key in CAUSE_KEYS:
        usable=[r for r in data if r['reliable']]
        # Never correlate across a missing/unreliable interval.
        for lag in range(-3,4):
            a=[]; c=[]
            for i in range(1,len(usable)):
                j=i+lag
                if not 1<=j<len(usable): continue
                if usable[i]['sequence']!=usable[i-1]['sequence']+1 or usable[j]['sequence']!=usable[j-1]['sequence']+1: continue
                if abs(usable[j]['sequence']-usable[i]['sequence'])!=abs(lag): continue
                a.append(usable[i]['values'][key]-usable[i-1]['values'][key])
                c.append(usable[j]['values']['api_mean_ms']-usable[j-1]['values']['api_mean_ms'])
            cross.append(dict(run=path.name,**assignment,metric=key,lag_windows=lag,lag_seconds=lag*median([r['seconds'] for r in usable]),correlation=corr(a,c),pairs=len(a)))
    return output,cross

def diagnostic_score(path):
    assignment=read(path/'assignment.json'); predictions=rows(path/'predictions.jsonl')
    ranges=pulses(path); output=[]
    for model in ('threshold','response'):
        votes=[]; evaluated=0
        for on,off in ranges:
            middle=(on['applied']+off['started'])/2
            votes += [p[model+'_cause'] for p in predictions if middle<=p['t']<=off['started']]
        stable=[v for v in votes if v not in ('calibrating','pending','unavailable')]
        winner=max(sorted(set(stable)),key=stable.count) if stable else 'unavailable'
        output.append(dict(run=path.name,**assignment,method=model,predicted=winner,correct=winner==assignment['scenario'],
                           plateau_windows=len(votes),available_windows=len(stable),window_correct=sum(v==assignment['scenario'] for v in votes)))
    return output

def prediction_score(path,plan):
    """Independent latency truth from exact request logs, aligned to sample ends.

    Onset is the start of the first of two consecutive degraded *request* windows.
    Alarms must precede that start, not merely precede delayed confirmation.
    Forecast alarms during ongoing degradation are detections, never predictions.
    """
    data=rows(path/'measurements.jsonl'); raw=rows(path/'raw.jsonl'); requests=rows(path/'requests.jsonl')
    anchor=monotonic_origin(rows(path/'wrapped-requests.jsonl'))
    uncertainty=anchor['uncertainty']+max(r['scrape_seconds'] for r in raw)
    observed=[]
    for frame,previous,current in zip(data,raw,raw[1:]):
        left=previous['monotonic']; right=current['monotonic']
        chosen=[r for r in requests if left<anchor['origin']+r['elapsed_seconds']<=right and r.get('status',0)>0]
        ys=sorted(r['latency_ms'] for r in chosen)
        p95=ys[max(0,math.ceil(.95*len(ys))-1)] if ys else None
        observed.append(dict(t=frame['t'],start=frame['t']-frame['seconds'],p95_ms=p95,count=len(ys),degraded=p95 is not None and p95>=plan['degradation_p95_ms']))
    onsets=[]; episodes=[]; active=False; consecutive=0
    for i,w in enumerate(observed):
        consecutive=consecutive+1 if w['degraded'] else 0
        if consecutive>=2 and not active:
            onsets.append(observed[i-1]['start']); episodes.append([observed[i-1]['start'],observed[-1]['t']]); active=True
        if not w['degraded'] and active: episodes[-1][1]=w['start']; active=False
    predictions=rows(path/'predictions.jsonl'); output=[]
    for method in ('threshold','response'):
        alarms=[]; previous=False
        for p in predictions:
            alarm=p[method+'_alarm']
            if alarm and not previous: alarms.append(p['emitted_t'])
            previous=alarm
        leads=[]; false=0; unscored=0; reactive=0
        horizon=plan['forecast_horizon_seconds']
        eligible=[]
        for alarm in alarms:
            if any(start<=alarm<end for start,end in episodes): reactive+=1; continue
            if alarm+horizon>observed[-1]['t']: unscored+=1; continue
            eligible.append(alarm)
            if not any(uncertainty<onset-alarm<=horizon for onset in onsets): false+=1
        for onset in onsets:
            prior=[onset-a for a in eligible if uncertainty<onset-a<=horizon]
            if prior: leads.append(max(prior))
        normal_seconds=sum(w['t']-w['start'] for w in observed if not w['degraded'])
        output.append(dict(run=path.name,**read(path/'assignment.json'),method=method,onsets=len(onsets),predicted_onsets=len(leads),lead_seconds=leads,
                           alarm_episodes=len(alarms),false_early_alarms=false,reactive_alarms=reactive,unscored_alarms=unscored,
                           normal_seconds=normal_seconds,clock_uncertainty_seconds=uncertainty))
    return output,observed
