"""Independent fixed-1s HTTP response audit. Never used by online forecasts."""
import math,statistics as st
from stage10_analysis import read
from stage11_data import truth,requests
from stage11_model import slope
from stage11_response import corr

def windows(path):
    a=read(path/'assignment.json');data=truth(path,list(range(a['duration_seconds']+1)))
    sums=[[0,0.,0.] for _ in data]
    for r in requests(path):
        i=math.ceil(r['elapsed_seconds'])-1
        if 0<=i<len(sums) and r.get('status',0)>0:
            n,s,ss=sums[i];y=r['latency_ms'];sums[i]=[n+1,s+y,ss+y*y]
    for w,(n,s,ss) in zip(data,sums):
        w.update(http_count=n,mean_ms=s/n if n else None,
            request_variance_ms2=max(0,(ss-s*s/n)/(n-1)) if n>1 else None)
    if (path/'incomplete-case.json').exists():
        known=read(path/'incomplete-case.json')['truth_known_through_seconds']
        for w in data:
            w['truth_complete']=w['end']<=known
            if not w['truth_complete']:w.update(p95_ms=None,mean_ms=None,request_variance_ms2=None)
    return data

def describe(path,data=None):
    a=read(path/'assignment.json');data=windows(path) if data is None else data
    output=[];curves=[];prior={}
    for pulse,event in enumerate(a.get('pulses',[])):
        on=event['on'];off=event['off'];end=event['end']
        before=[w for w in data if on-18<=w['start'] and w['end']<=on]
        during=[w for w in data if on+2<=w['start'] and w['end']<=off]
        after=[w for w in data if off<=w['start'] and w['end']<=end]
        force_windows=[w for w in data if on<=w['start'] and w['end']<=off]
        base_rate=sum(w['started'] for w in before)/18
        force=sum(w['started'] for w in force_windows)/(off-on)-base_rate
        baseline_count=sum(w['count'] for w in before)
        baseline_error_fraction=sum(w['errors'] for w in before)/max(1,baseline_count)
        baseline_success_fraction=sum(w['ok'] for w in before)/(18*a['base_rps'])
        baseline_slo_seconds=sum(w['p95_ms'] is not None and w['p95_ms']>=200 for w in before)
        healthy_baseline=len(before)==18 and all(w['p95_ms'] is not None and w['p95_ms']<200 for w in before) and baseline_error_fraction<=.01 and baseline_success_fraction>=.95
        for key in ('mean_ms','p95_ms'):
            good=[w for w in before if w[key] is not None]
            exposed=[w for w in during if w[key] is not None]
            if len(good)<12 or len(exposed)<3:continue
            ys=[w[key] for w in good];base=st.median(ys)
            noise=max(1.,3*1.4826*st.median(abs(y-base) for y in ys))
            effect=st.mean(w[key] for w in exposed)-base;band=max(noise,.1*abs(effect));resolved=abs(effect)>noise
            lower=upper=confirmed=tau=r2=None
            for f,g in zip(after,after[1:]):
                if f['end']==g['start'] and all(w[key] is not None and abs(w[key]-base)<=band for w in (f,g)):
                    lower=f['start']-off;upper=f['end']-off;confirmed=g['end']-off;break
            decay=[(w['end']-off,math.log(abs(w[key]-base))) for w in after
                if w[key] is not None and (w[key]-base)*effect>0 and abs(w[key]-base)>band]
            if resolved and len(decay)>=3:
                b=slope(decay);intercept=st.mean(y for t,y in decay)-b*st.mean(t for t,y in decay)
                den=sum((y-st.mean(v for t,v in decay))**2 for t,y in decay)
                r2=1-sum((y-intercept-b*t)**2 for t,y in decay)/den if den else None
                if b<0 and r2 is not None and r2>=.5:tau=-1/b
            b=slope([(w['end'],w[key]) for w in good]);mt=st.mean(w['end'] for w in good);my=st.mean(ys)
            residual=[w[key]-my-b*(w['end']-mt) for w in good]
            pairs=[(i,i+1) for i in range(len(good)-1) if good[i]['end']==good[i+1]['start']]
            common=dict(run=path.name,split=a['split'],fraction=a['fraction'],pulse=pulse,metric='http_'+key)
            previous=prior.get(key)
            baseline_recovered=not previous or not previous['resolved'] or (previous['confirmation_seconds'] is not None and previous['off']+previous['confirmation_seconds']<=on-18)
            output.append(dict(**common,base=base,delta=effect,actual_delta_rps=force,base_rate=base_rate,
                nominal_delta_rps=a['base_rps']*event['fraction'],healthy_baseline=healthy_baseline,
                baseline_error_fraction=baseline_error_fraction,baseline_success_fraction=baseline_success_fraction,
                baseline_slo_seconds=baseline_slo_seconds,baseline_recovered=baseline_recovered,
                susceptibility=effect/force if abs(force)>1 else None,resolved=resolved,noise_band=noise,
                return_lower_seconds=lower if resolved else None,return_upper_seconds=upper if resolved else None,
                confirmation_seconds=confirmed if resolved else None,tau_seconds=tau,decay_r2=r2,
                recovery_censored=bool(resolved and upper is None),recovery_limit_seconds=end-off,
                variance=st.variance(ys),detrended_variance=st.variance(residual),
                acf1=corr([ys[i] for i,j in pairs],[ys[j] for i,j in pairs]),
                detrended_acf1=corr([residual[i] for i,j in pairs],[residual[j] for i,j in pairs]),samples=len(good)))
            prior[key]=dict(resolved=resolved,confirmation_seconds=confirmed,off=off)
            for w in data:
                if on-8<=w['end']<=end and w[key] is not None:
                    curves.append(dict(**common,time_from_on=w['end']-on,time_from_off=w['end']-off,delta=w[key]-base,value=w[key]))
    return output,curves

def ramp_recovery(path,data=None):
    """Descriptive recovery after the final ramp removal, with actual actuator timing."""
    a=read(path/'assignment.json');data=windows(path) if data is None else data
    if a['scenario'] not in ('load','sql','tcp'):return []
    duration=a['duration_seconds'];off=None;started=None
    if a['scenario']=='load':
        high=[i for i,r in enumerate(a['rates']) if r>a['base_rps']/30+1e-6]
        if high:started=off=(max(high)+1)*a['step_seconds']
    else:
        import json
        origin=read(path/'clock-anchor-baseline.json')['origin']
        for line in (path/'interventions.jsonl').read_text().splitlines():
            e=json.loads(line);action=e['action']
            if isinstance(action['at'],(int,float)) and not action.get('sql_ms') and not action.get('tcp_ms'):
                started=e['started']-origin;off=e['completed']-origin;break
    before=[w for w in data if 12<=w['start'] and w['end']<=30]
    end_force=min(duration,started if started is not None else duration)
    exposed=[w for w in data if end_force-8<=w['start'] and w['end']<=end_force]
    after=[w for w in data if off is not None and off<=w['start']]
    result=[]
    for key in ('mean_ms','p95_ms'):
        ys=[w[key] for w in before if w[key] is not None];es=[w[key] for w in exposed if w[key] is not None]
        common=dict(run=path.name,split=a['split'],scenario=a['scenario'],metric='http_'+key,
            removal_started=started,removal_completed=off,observation_after_seconds=max(0,duration-off) if off is not None else 0,
            baseline_samples=len(ys),healthy_baseline=len(before)==18 and all(w['p95_ms'] is not None and w['p95_ms']<200 for w in before))
        if len(ys)<12 or len(es)<3:
            result.append(dict(**common,resolved=False,note='insufficient baseline or pre-removal observations'));continue
        base=st.median(ys);noise=max(1.,3*1.4826*st.median(abs(y-base) for y in ys));effect=st.mean(es)-base
        resolved=abs(effect)>noise;band=max(noise,.1*abs(effect));lower=upper=confirmed=tau=r2=None
        for f,g in zip(after,after[1:]):
            if f['end']==g['start'] and all(w[key] is not None and abs(w[key]-base)<=band for w in (f,g)):
                lower=f['start']-off;upper=f['end']-off;confirmed=g['end']-off;break
        decay=[(w['end']-off,math.log(abs(w[key]-base))) for w in after
               if w[key] is not None and (w[key]-base)*effect>0 and abs(w[key]-base)>band]
        if resolved and len(decay)>=3:
            b=slope(decay);intercept=st.mean(y for t,y in decay)-b*st.mean(t for t,y in decay)
            den=sum((y-st.mean(v for t,v in decay))**2 for t,y in decay)
            r2=1-sum((y-intercept-b*t)**2 for t,y in decay)/den if den else None
            if b<0 and r2 is not None and r2>=.5:tau=-1/b
        result.append(dict(**common,base=base,delta=effect,noise_band=noise,resolved=resolved,
            return_lower_seconds=lower if resolved else None,return_upper_seconds=upper if resolved else None,
            confirmation_seconds=confirmed if resolved else None,tau_seconds=tau,decay_r2=r2,
            recovery_censored=bool(resolved and upper is None),
            note='finite observation after actual removal; unresolved or unobserved recovery is not zero'))
    return result
