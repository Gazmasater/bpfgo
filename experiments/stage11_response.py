"""Descriptive response estimates and calibration-only parameter fitting."""
import math,statistics as st
from stage10_analysis import rows,read
from stage11_model import slope
from stage11_data import truth

KEYS=('acquire_ms','server_ms','rtt_ms','roundtrip_ms','api_mean_ms','api_p95_ms')
FLOORS=dict(acquire_ms=.05,server_ms=.1,rtt_ms=.1,roundtrip_ms=.1,api_mean_ms=.1,api_p95_ms=1.)
def corr(x,y):
    if len(x)<3:return None
    mx=st.mean(x);my=st.mean(y);den=math.sqrt(sum((a-mx)**2 for a in x)*sum((b-my)**2 for b in y))
    return sum((a-mx)*(b-my) for a,b in zip(x,y))/den if den else None
def describe(path):
    assignment=read(path/'assignment.json');data=rows(path/'measurements.jsonl');origin=read(path/'clock-anchor-baseline.json')['origin']
    effects=[];curves=[];fluctuations=[];prior={}
    actual=truth(path,list(range(assignment['duration_seconds']+1))) if assignment.get('pulses') else []
    def select(start,end):
        return [f for f in data if f['reliable'] and start<=f['t']-origin-f['seconds'] and f['t']-origin<=end]
    for pulse,event in enumerate(assignment.get('pulses',[])):
        on=event['on'];off=event['off'];end=event['end'];before=select(on-18,on);during=select(on+2,off);after=select(off,end)
        common=dict(run=path.name,split=assignment['split'],fraction=assignment['fraction'],pulse=pulse,nominal_delta_rps=assignment['base_rps']*event['fraction'])
        if len(before)<6 or len(during)<2:continue
        base_windows=[w for w in actual if on-18<=w['start'] and w['end']<=on]
        force_windows=[w for w in actual if on<=w['start'] and w['end']<=off]
        base_rate=sum(w['started'] for w in base_windows)/sum(w['end']-w['start'] for w in base_windows)
        force=sum(w['started'] for w in force_windows)/sum(w['end']-w['start'] for w in force_windows)-base_rate
        for key in KEYS:
            previous=prior.get(key)
            baseline_recovered=not previous or not previous['resolved'] or (previous['confirmation_seconds'] is not None and previous['off']+previous['confirmation_seconds']<=on-18)
            ys=[f['values'][key] for f in before];base=st.median(ys)
            mad=st.median(abs(y-base) for y in ys);noise=max(FLOORS[key],3*1.4826*mad)
            effect=st.mean(f['values'][key] for f in during)-base;band=max(noise,.1*abs(effect));resolved=abs(effect)>noise
            tau=None;r2=None;lower=None;upper=None;confirmed=None
            for a,b in zip(after,after[1:]):
                if b['sequence']==a['sequence']+1 and all(abs(f['values'][key]-base)<=band for f in (a,b)):
                    lower=max(0,a['t']-origin-a['seconds']-off);upper=a['t']-origin-off;confirmed=b['t']-origin-off;break
            decay=[(f['t']-origin-off,math.log(abs(f['values'][key]-base))) for f in after
                if (f['values'][key]-base)*effect>0 and abs(f['values'][key]-base)>band]
            if resolved and len(decay)>=3:
                b=slope(decay);a=st.mean(y for x,y in decay)-b*st.mean(x for x,y in decay)
                den=sum((y-st.mean(v for t,v in decay))**2 for x,y in decay)
                r2=1-sum((y-a-b*x)**2 for x,y in decay)/den if den else None
                if b<0 and r2 is not None and r2>=.5:tau=-1/b
            effects.append(dict(**common,metric=key,base=base,delta=effect,actual_delta_rps=force,base_rate=base_rate,
                susceptibility=effect/force if abs(force)>1 else None,resolved=resolved,noise_band=noise,baseline_recovered=baseline_recovered,
                return_lower_seconds=lower if resolved else None,return_upper_seconds=upper if resolved else None,
                confirmation_seconds=confirmed if resolved else None,tau_seconds=tau,decay_r2=r2,
                recovery_censored=bool(resolved and upper is None),recovery_limit_seconds=end-off,samples=len(before)))
            prior[key]=dict(resolved=resolved,confirmation_seconds=confirmed,off=off)
            b=slope([(f['t'],f['values'][key]) for f in before]);mt=st.mean(f['t'] for f in before);my=st.mean(ys)
            detrended=[f['values'][key]-my-b*(f['t']-mt) for f in before]
            pairs=[(i,i+1) for i in range(len(before)-1) if before[i+1]['sequence']==before[i]['sequence']+1]
            fluctuations.append(dict(**common,metric=key,variance=st.variance(ys),detrended_variance=st.variance(detrended),
                acf1=corr([ys[i] for i,j in pairs],[ys[j] for i,j in pairs]),
                detrended_acf1=corr([detrended[i] for i,j in pairs],[detrended[j] for i,j in pairs]),
                interval_seconds=st.median(f['seconds'] for f in before),samples=len(before)))
            for f in select(on-8,end):
                curves.append(dict(**common,metric=key,time_from_on=f['t']-origin-on,time_from_off=f['t']-origin-off,
                    delta=f['values'][key]-base,value=f['values'][key],arrival_rps=f['arrival_rps']))
    return effects,fluctuations,curves

def calibrate(base,capacity):
    names=[];effects=[];by_cause={'sql':[],'tcp':[]};queue_scales=[]
    for name in read(base/'completed.json'):
        p=base/name;a=read(p/'assignment.json')
        if a['split']!='calibration':continue
        names.append(name)
        if a['scenario']=='pulse':
            effects+=describe(p)[0]
            origin=read(p/'clock-anchor-baseline.json')['origin']
            for f in rows(p/'measurements.jsonl'):
                if f['reliable'] and 12<f['t']-origin<30 and a['fraction']<=.8:
                    gap=capacity['capacity_rps']-f['arrival_rps']
                    if gap>0:queue_scales.append(max(0,f['values']['api_p95_ms']-f['values']['roundtrip_ms'])*gap)
        if a['scenario'] in by_cause:
            key='server_ms' if a['scenario']=='sql' else 'rtt_ms'
            fs=[f for f in rows(p/'measurements.jsonl') if f['reliable'] and f['values']['api_p95_ms']<200]
            for i,f in enumerate(fs):
                for g in fs[i+1:]:
                    dx=g['values'][key]-f['values'][key]
                    if dx>10:by_cause[a['scenario']].append((g['values']['api_p95_ms']-f['values']['api_p95_ms'])/dx)
    grid=[]
    for fraction in (.5,.7,.8,.9,.95):
        rs=[r for r in effects if r['fraction']==fraction and r['metric']=='api_p95_ms' and r['susceptibility'] is not None and r['baseline_recovered']]
        if not rs:
            grid.append(dict(load=fraction*capacity['capacity_rps'],gain_p95_per_rps=None,tau_seconds=None,tau_identified=False,tau_note='no valid calibration response'))
            continue
        ts=[r['tau_seconds'] for r in rs if r['tau_seconds'] is not None]
        grid.append(dict(load=fraction*capacity['capacity_rps'],gain_p95_per_rps=max(0,st.median(r['susceptibility'] for r in rs)),
            tau_seconds=st.median(ts) if ts else 0.,tau_identified=bool(ts),
            tau_note='measured exponential decay' if ts else 'unidentified; quasi-static response limit, not a measured zero relaxation time'))
    return dict(capacity_rps=capacity['capacity_rps'],pool_connections=120,slo_ms=200,history_seconds=16,
        minimum_history_seconds=10,horizons=[10,20,30],confirmation_windows=2,response=grid,
        response_available=any(r['gain_p95_per_rps'] is not None for r in grid),response_complete=all(r['gain_p95_per_rps'] is not None for r in grid),
        gain_sql=max(0,st.median(by_cause['sql'])) if by_cause['sql'] else 1.,
        gain_tcp=max(0,st.median(by_cause['tcp'])) if by_cause['tcp'] else 1.,calibration_runs=names,
        queue_tail_scale=st.median(queue_scales) if queue_scales else math.log(20)*1000,
        method='finite pulse response gain; causal ramp convolution; unresolved tau uses quasi-static limit; no machine learning')
