"""Deterministic blind causal-template and threshold monitors, no file access.

Only step(measurement) is called during held-out acquisition. Model parameters
come from complete calibration runs. Neither class sees intervention metadata.
"""
import math
import statistics as st

CAUSE_KEYS=('acquire_ms','server_ms','rtt_ms','roundtrip_ms')
CAUSES=('pool','sql','tcp')

def dot(a,b): return sum(x*y for x,y in zip(a,b))
def norm(x): return math.sqrt(dot(x,x))

class BlindMonitor:
    def __init__(self,model,plan):
        self.model=model; self.plan=plan; self.baseline=[]; self.history=[]
        self.previous={}; self.streak={}

    def confirm(self,name,value):
        self.streak[name]=self.streak.get(name,0)+1 if self.previous.get(name)==value else 1
        self.previous[name]=value
        return value if self.streak[name]>=self.plan['confirmation_windows'] else 'pending'

    def step(self,frame):
        result=dict(sequence=frame['sequence'],t=frame['t'],valid=frame['reliable'],
                    threshold_cause='unavailable',response_cause='unavailable',threshold_alarm=False,response_alarm=False)
        if not frame['reliable']:
            self.history=[]; self.previous={}; self.streak={}; return result
        v=frame['values']
        if len(self.baseline)<self.plan['baseline_windows']:
            self.baseline.append(v); result['threshold_cause']=result['response_cause']='calibrating'; return result
        base={k:st.median(x[k] for x in self.baseline) for k in v}
        residual=[max(0,v[k]-base[k]) for k in CAUSE_KEYS]
        scaled=[x/s for x,s in zip(residual,self.model['noise_scale'])]
        a,s,r,_=scaled
        simple='sql' if s>1 else 'tcp' if r>1 else 'pool' if a>1 else 'control'
        result['threshold_cause']=self.confirm('threshold',simple)
        cosines={c:dot(scaled,self.model['directions'][c])/max(1e-12,norm(scaled)) for c in CAUSES}
        winner=max(cosines,key=cosines.get)
        response='control' if max(a,s,r)<=1 else winner if cosines[winner]>=.75 else 'unknown'
        result['response_cause']=self.confirm('response',response)
        result['cosines']=cosines; result['scaled_residual']=scaled
        # Infer forcing from the calibrated response column y = chi*f. Forecast
        # f using past measurements only; map it back to API p95 with chi_API.
        slo=self.plan['degradation_p95_ms']
        threshold=v['api_p95_ms']>=slo
        result['threshold_alarm']=self.confirm('threshold_alarm',str(threshold))=='True'
        gain=[g/s for g,s in zip(self.model['gains'][winner],self.model['noise_scale'])]
        forcing=max(0,dot(scaled,gain)/max(1e-12,dot(gain,gain)))
        if self.history and self.history[-1][2]!=winner: self.history=[]
        self.history.append((frame['t'],forcing,winner))
        self.history=self.history[-4:]
        forecast=None
        if len(self.history)==4 and self.history[-1][0]-self.history[0][0]<=4*self.plan['sample_seconds']*2:
            t0=self.history[0][0]; ts=[t-t0 for t,_,_ in self.history]; ys=[y for _,y,_ in self.history]
            mt=st.mean(ts); my=st.mean(ys)
            slope=sum((t-mt)*(y-my) for t,y in zip(ts,ys))/max(1e-12,sum((t-mt)**2 for t in ts))
            future=max(0,forcing+max(0,slope)*self.plan['forecast_horizon_seconds'])
            forecast=base['api_p95_ms']+self.model['api_gain'][winner]*future
        result['inferred_forcing_ms']=forcing
        result['predicted_p95_ms']=forecast
        warning=forecast is not None and forecast>=slo and response in CAUSES
        result['response_alarm']=self.confirm('response_alarm',str(warning))=='True'
        return result
