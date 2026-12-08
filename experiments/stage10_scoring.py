"""Forecast scoring amendment fixed during calibration, before held-out data.

Unknown measurement intervals censor outcomes; they are neither successes nor
false alarms. Exact emission times already include collection delay. A long
scrape elsewhere in a run is not uncertainty on an otherwise known emission.
"""
import json
import math
from stage10_analysis import rows,read,monotonic_origin

def prediction_score(path,plan):
    data=rows(path/'measurements.jsonl'); raw=rows(path/'raw.jsonl'); requests=rows(path/'requests.jsonl')
    anchor=monotonic_origin(rows(path/'wrapped-requests.jsonl'))
    uncertainty=anchor['uncertainty']; observed=[]
    for frame,previous,current in zip(data,raw,raw[1:]):
        left=previous['monotonic']; right=current['monotonic']; quantiles=[]
        for origin in (anchor['lower'],anchor['origin'],anchor['upper']):
            ys=sorted(r['latency_ms'] for r in requests if left<origin+r['elapsed_seconds']<=right and r.get('status',0)>0)
            quantiles.append(ys[max(0,math.ceil(.95*len(ys))-1)] if ys else None)
        signs=[q is not None and q>=plan['degradation_p95_ms'] for q in quantiles]
        scorable=frame['reliable'] and all(q is not None for q in quantiles) and len(set(signs))==1
        observed.append(dict(t=right,start=left,p95_ms=quantiles[1],scorable=scorable,degraded=signs[1],
                             timing_ambiguous=len(set(signs))!=1))
    episodes=[]; consecutive=0; active=False
    for i,w in enumerate(observed):
        high=w['scorable'] and w['degraded']
        consecutive=consecutive+1 if high else 0
        if consecutive>=2 and not active:
            before=observed[i-2] if i>=2 else None
            known=bool(before and before['scorable'] and not before['degraded'])
            episodes.append(dict(start=observed[i-1]['start'],end=observed[-1]['t'],confirmed=w['t'],known_onset=known)); active=True
        if not high and active: episodes[-1]['end']=w['start']; active=False
    horizon=plan['forecast_horizon_seconds']
    def covered(a,b):
        return b>a and sum(max(0,min(w['t'],b)-max(w['start'],a)) for w in observed if w['scorable'])>=b-a-1e-6
    def horizon_end(t):
        end=t+horizon
        for i,w in enumerate(observed[:-1]):
            if w['start']<=end<=w['t']: return observed[i+1]['t']
        return None
    forecastable=[e for e in episodes if e['known_onset'] and covered(e['start']-horizon,e['confirmed'])]
    predictions=rows(path/'predictions.jsonl'); output=[]
    normal_seconds=0
    for w in observed:
        end=horizon_end(w['t'])
        if w['scorable'] and not w['degraded'] and end is not None and covered(w['start'],end): normal_seconds+=w['t']-w['start']
    for method in ('threshold','response'):
        alarms=[]; previous=False
        for p in predictions:
            alarm=p[method+'_alarm']
            if alarm and not previous: alarms.append(p['emitted_t'])
            previous=alarm
        leads={}; false=0; unscored=0; reactive=0
        for alarm in alarms:
            if any(e['start']<=alarm<e['end'] for e in episodes): reactive+=1; continue
            candidates=[e for e in episodes if e['known_onset'] and 0<e['start']-alarm<=horizon]
            matching=[e for e in candidates if e['start']-alarm>uncertainty and covered(alarm,e['confirmed'])]
            if matching:
                for e in matching: leads[e['start']]=max(leads.get(e['start'],0),e['start']-alarm)
            else:
                end=horizon_end(alarm)
                if candidates or end is None or not covered(alarm,end): unscored+=1
                else: false+=1
        confirmed_leads=[leads[e['start']] for e in forecastable if e['start'] in leads]
        output.append(dict(run=path.name,**read(path/'assignment.json'),method=method,onsets=len(forecastable),
            known_onsets=sum(e['known_onset'] for e in episodes),censored_onsets=len(episodes)-len(forecastable),
            predicted_onsets=len(confirmed_leads),lead_seconds=confirmed_leads,
            alarm_episodes=len(alarms),false_early_alarms=false,reactive_alarms=reactive,unscored_alarms=unscored,
            normal_seconds=normal_seconds,clock_uncertainty_seconds=uncertainty,
            unavailable_windows=sum(not w['scorable'] for w in observed)))
    return output,observed
