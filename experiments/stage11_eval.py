"""Frozen outcome scoring. Future truth is used only here, never in forecasts."""
from stage10_analysis import rows,read
from stage11_data import truth

def episodes(observed,slo=200):
    result=[];count=0;active=False
    for i,w in enumerate(observed):
        high=w['p95_ms'] is not None and w['p95_ms']>=slo
        count=count+1 if high else 0
        if count>=2 and not active:
            previous=observed[i-2] if i>=2 else None
            result.append(dict(start=observed[i-1]['start'],confirmed=w['end'],end=observed[-1]['end'],
                known=bool(previous and previous['p95_ms'] is not None and previous['p95_ms']<slo)))
            active=True
        if not high and active:result[-1]['end']=w['start'];active=False
    return result

def evaluate(predictions,observed,uncertainty=0):
    es=episodes(observed)
    def covered(a,b):
        return b>a and sum(max(0,min(w['end'],b)-max(w['start'],a)) for w in observed if w['p95_ms'] is not None)>=b-a-1e-6
    eligible=[e for e in es if e['known'] and covered(e['start']-30,e['confirmed'])]
    scores=[];alarms=[]
    for method in ('threshold','trend','queue','response'):
        for horizon in (10,20,30):
            key=method+'_'+str(horizon);previous=False;found={};counts=dict(useful=0,late=0,reactive=0,false=0,censored=0)
            for p in predictions:
                alarm=p['alarms'].get(key,False)
                if alarm and not previous:
                    t=p['emitted_relative'];kind=None;lead=None;onset=None
                    current=[e for e in es if e['start']<=t<e['end']]
                    future=[e for e in es if e['known'] and t<e['start']<=t+30+uncertainty]
                    if current:
                        e=current[0]
                        kind='reactive' if e['start']+uncertainty<=t<e['end']-uncertainty else 'censored'
                    elif future:
                        e=future[0];lead=e['start']-t;onset=e['start']
                        if not covered(t,e['confirmed']):kind='censored'
                        elif lead-uncertainty>=10 and lead+uncertainty<=30:
                            kind='useful';found[e['start']]=max(found.get(e['start'],0),lead)
                        elif lead-uncertainty>0 and lead+uncertainty<10:kind='late'
                        else:kind='censored'
                    else:kind='false' if covered(t,t+30) else 'censored'
                    counts[kind]+=1;alarms.append(dict(method=method,horizon=horizon,t=t,kind=kind,lead_seconds=lead,onset=onset))
                previous=alarm
            hit=[found[e['start']] for e in eligible if e['start'] in found]
            scored=sum(counts[k] for k in ('useful','late','reactive','false'))
            normal=sum(w['end']-w['start'] for w in observed if w['p95_ms'] is not None and w['p95_ms']<200 and covered(w['end'],w['end']+30))
            scores.append(dict(method=method,horizon=horizon,events=len(eligible),detected=len(hit),lead_seconds=hit,
                all_events=len(es),excluded_events=len(es)-len(eligible),**counts,scored_alarms=scored,
                false_discovery_fraction=counts['false']/scored if scored else None,normal_seconds=normal))
    return scores,alarms,es

def score_run(path):
    a=read(path/'assignment.json');anchor=read(path/'clock-anchor-baseline.json')
    observed=truth(path,list(range(a['duration_seconds']+1)))
    predictions=rows(path/'predictions.jsonl')
    for p in predictions:p['emitted_relative']=p['emitted_t']-anchor['origin']
    scores,alarms,es=evaluate(predictions,observed,anchor['uncertainty'])
    return scores,alarms,es,observed
