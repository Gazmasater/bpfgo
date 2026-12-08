"""Truth and capacity summaries; these are never imported by the online model."""
import bisect,csv,json,math,statistics as st
from pathlib import Path
from stage10_analysis import rows,read,monotonic_origin
def csvsave(p,data):
    if not data:return
    with p.open('w',newline='',encoding='utf8') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in data for k in r)));w.writeheader();w.writerows(data)
def percentile(v,q=.95):
    return sorted(v)[max(0,math.ceil(q*len(v))-1)] if v else None
def requests(p):
    with (p/'requests.jsonl').open() as f:
        for line in f:yield json.loads(line)
def truth(p,edges):
    out=[dict(start=a,end=b,count=0,ok=0,errors=0,drops=0,started=0,latencies=[],schedule_lags=[]) for a,b in zip(edges,edges[1:])]
    for r in requests(p):
        i=bisect.bisect_left(edges,r['elapsed_seconds'])-1
        if 0<=i<len(out):
            w=out[i];w['count']+=1
            w['ok']+=r.get('status')==200 and not r.get('error')
            w['drops']+=r.get('error')=='scheduler_dropped'
            w['errors']+=bool(r.get('error')) or r.get('status')!=200
            if r.get('status',0)>0:w['latencies'].append(r['latency_ms'])
        if r.get('started_elapsed_seconds',0)>0:
            i=bisect.bisect_left(edges,r['started_elapsed_seconds'])-1
            if 0<=i<len(out):
                out[i]['started']+=1
                out[i]['schedule_lags'].append(1000*(r['started_elapsed_seconds']-r['scheduled_elapsed_seconds']))
    for w in out:
        w['p95_ms']=percentile(w.pop('latencies'));w['scheduler_lag_p95_ms']=percentile(w.pop('schedule_lags'))
        w['success_rps']=w['ok']/(w['end']-w['start']);w['started_rps']=w['started']/(w['end']-w['start'])
    return out
def capacity(p):
    a=read(p/'assignment.json');step=a['step_seconds'];edges=list(range(0,a['duration_seconds']+1,1));ts=truth(p,edges)
    fs=rows(p/'measurements.jsonl');anchor=read(p/'clock-anchor-baseline.json')['origin'];result=[]
    for i,rate in enumerate(a['rates']):
        start=i*step+step/2;end=(i+1)*step
        selected=[w for w in ts if start<=w['start'] and w['end']<=end]
        measurements=[f for f in fs if start<=f['t']-anchor-f['seconds'] and f['t']-anchor<=end]
        n=sum(w['count'] for w in selected);ok=sum(w['ok'] for w in selected);sec=sum(w['end']-w['start'] for w in selected)
        result.append(dict(run=p.name,rate=30*rate,success_rps=ok/sec,started_rps=sum(w['started'] for w in selected)/sec,
            success_fraction_of_demand=ok/(sec*30*rate),error_fraction=sum(w['errors'] for w in selected)/max(1,n),
            scheduler_drops=sum(w['drops'] for w in selected),scheduler_lag_ms=st.median(w['scheduler_lag_p95_ms'] for w in selected if w['scheduler_lag_p95_ms'] is not None),
            median_window_p95_ms=st.median(w['p95_ms'] for w in selected if w['p95_ms'] is not None),
            reliable_fraction=sum(f['reliable'] for f in measurements)/max(1,len(measurements)),
            pg_cpu_cores=st.median(f['pg_cpu_cores'] for f in measurements) if measurements else None))
    return result
if __name__=='__main__':
    import sys
    base=Path(sys.argv[1]);data=[]
    for name in read(base/'completed.json'):data+=capacity(base/name)
    csvsave(base/'capacity-summary.csv',data);print(json.dumps(data,indent=2))
