"""Causal, measurement-only forecasts. No filesystem, schedules or truth access."""
import math
import statistics as st

def slope(points):
    if len(points)<3:return 0.
    tx=st.mean(t for t,x in points);mx=st.mean(x for t,x in points)
    den=sum((t-tx)**2 for t,x in points)
    return sum((t-tx)*(x-mx) for t,x in points)/den if den else 0.

def interpolate(rows,load,key):
    rows=sorted(rows,key=lambda r:r['load'])
    if load<=rows[0]['load']:return rows[0][key]
    if load>=rows[-1]['load']:return rows[-1][key]
    for a,b in zip(rows,rows[1:]):
        if a['load']<=load<=b['load']:
            f=(load-a['load'])/(b['load']-a['load']);return a[key]+f*(b[key]-a[key])

def pool_wait_p95_ms(arrival_rps,service_ms,pods=30,connections=4):
    offered=arrival_rps/pods*service_ms/1000;rho=offered/connections
    if rho>=1:return 1e6
    term=offered**connections/math.factorial(connections)/(1-rho)
    probability=term/(sum(offered**k/math.factorial(k) for k in range(connections))+term)
    if probability<=.05:return 0.
    gap=connections*1000/service_ms-arrival_rps/pods
    return 1000*math.log(probability/.05)/gap

class Forecast:
    def __init__(self,model):
        self.model=model;self.history={'app':[],'queue':[],'response':[]};self.last=None;self.counts={}
    def step(self,frame):
        t=frame['t'];m=self.model
        if self.last is not None and t<=self.last:raise ValueError('non-monotonic input')
        self.last=t
        # Whitelist inputs, so metadata/schedule/future fields cannot affect output.
        values={k:frame['values'][k] for k in ('api_p95_ms','server_ms','rtt_ms','roundtrip_ms')}
        values['arrival_rps']=frame.get('arrival_rps',frame['requests']/frame['seconds'])
        keys={'app':('api_p95_ms','arrival_rps'),'queue':('roundtrip_ms','arrival_rps'),
              'response':('server_ms','rtt_ms','arrival_rps')}
        valid={'app':frame.get('app_reliable',frame['reliable']),
               'queue':frame.get('queue_reliable',frame['reliable']),'response':frame['reliable']}
        enough={};slopes={}
        for kind,names in keys.items():
            valid[kind]=bool(valid[kind] and all(values[k] is not None and math.isfinite(values[k]) for k in names))
            if valid[kind]:
                self.history[kind].append((t,{k:values[k] for k in names}))
                self.history[kind]=[x for x in self.history[kind] if t-x[0]<=m['history_seconds']]
            else:self.history[kind]=[]
            history=self.history[kind]
            enough[kind]=len(history)>=6 and t-history[0][0]>=m['minimum_history_seconds']
            slopes[kind]={k:slope([(t,v[k]) for t,v in history]) if enough[kind] else 0. for k in names}
        out=dict(t=t,sequence=frame['sequence'],usable=valid['app'],queue_usable=valid['queue'],response_usable=valid['response'],forecasts={},alarms={},margin=None)
        if not valid['app']:
            self.counts={};return out
        lam=values['arrival_rps'];out['margin']=1-lam/m['capacity_rps']
        for horizon in m['horizons']:
            h=str(horizon);y=values['api_p95_ms'];queue=None
            if valid['queue']:
                future_load=max(0,lam+slopes['queue']['arrival_rps']*horizon)
                service=max(.01,values['roundtrip_ms']+slopes['queue']['roundtrip_ms']*horizon)
                gap=m['capacity_rps']-future_load
                host_tail=1e6 if gap<=0 else m.get('queue_tail_scale',math.log(20)*1000)/gap
                queue=service+max(host_tail,pool_wait_p95_ms(future_load,service))
            trend=y+slopes['app']['api_p95_ms']*horizon
            physics=None
            grid=[r for r in m['response'] if r['gain_p95_per_rps'] is not None]
            if valid['response'] and grid and min(r['load'] for r in grid)<=lam<=max(r['load'] for r in grid):
                tau=max(.01,interpolate(grid,lam,'tau_seconds'))
                ramp=horizon-tau*(1-math.exp(-horizon/tau))
                gain=interpolate(grid,lam,'gain_p95_per_rps')
                physics=y+ramp*(gain*slopes['response']['arrival_rps']+m['gain_sql']*slopes['response']['server_ms']+m['gain_tcp']*slopes['response']['rtt_ms'])
            for method,prediction in [('threshold',y),('trend',trend),('queue',queue),('response',physics)]:
                key=method+'_'+h
                out['forecasts'][key]=max(0,prediction) if prediction is not None else None
                history_kind={'trend':'app','queue':'queue','response':'response'}.get(method,'app')
                condition=prediction is not None and (method=='threshold' or enough[history_kind]) and prediction>=m['slo_ms']
                self.counts[key]=self.counts.get(key,0)+1 if condition else 0
                out['alarms'][key]=self.counts[key]>=m['confirmation_windows']
        return out
