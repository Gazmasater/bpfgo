"""Measurement-only input contract. No scenario, schedule, amplitude or trial ID."""
import math
import re

KEYS = ('acquire_ms', 'server_ms', 'rtt_ms', 'roundtrip_ms', 'api_mean_ms', 'api_p95_ms')

def histogram(text, prefix):
    result={}
    for bound,value in re.findall(r'^'+re.escape(prefix)+r'_bucket\{le="([^"]+)"\} ([\d.eE+\-]+)$',text,re.M):
        result[float(bound)]=float(value)
    return result

def quantile_hist(old, new, q=.95):
    bins={}
    for uid,current in new.items():
        previous=old.get(uid,{})
        if not current or set(previous)!=set(current): return None
        for bound,value in current.items():
            delta=value-previous[bound]
            if delta<0: return None
            bins[bound]=bins.get(bound,0)+delta
    count=bins.get(float('inf'),0)
    if not count: return None
    target=count*q; lower=0.; before=0.
    for upper,n in sorted(bins.items()):
        if n>=target:
            if math.isinf(upper): return lower*1000
            return (lower+(upper-lower)*(target-before)/max(1,n-before))*1000
        lower,before=upper,n
    return None

def measurement(previous,current,legacy,server=None):
    old=previous['apps_parsed']; new=current['apps_parsed']; good=legacy['reliable']
    def diff(key):
        nonlocal good
        total=0
        for uid,m in new.items():
            v=m.get(key); p=old.get(uid,{}).get(key)
            if v is None or p is None or v<p: good=False; continue
            total+=v-p
        return total
    def mean(prefix):
        n=diff(prefix+'_count'); value=diff(prefix+'_sum')
        if n<=0: return None
        return value/n*1000
    values={name:mean(prefix) for name,prefix in [('acquire_ms','api_db_acquire_seconds'),('server_ms','api_db_server_seconds'),('rtt_ms','api_db_tcp_rtt_seconds'),('roundtrip_ms','api_db_query_roundtrip_seconds'),('api_mean_ms','api_observed_seconds')]}
    error_keys=['api_db_tcp_rtt_errors_total','api_experiment_holder_errors_total']
    if server is None: error_keys.append('api_db_server_clock_errors_total')
    for key in error_keys:
        if diff(key): good=False
    def h(raw): return {a['uid']:histogram(a['metrics'],'api_observed_seconds') for a in raw.get('apps',[]) if not a.get('error')}
    values['api_p95_ms']=quantile_hist(h(previous),h(current))
    if server is not None:
        before,after=server
        if before.get('error') or after.get('error') or not before.get('entries') or after.get('entries')!=before.get('entries') or after.get('calls',0)<=before.get('calls',0) or after.get('exec_ms',0)<before.get('exec_ms',0):
            good=False; values['server_ms']=None
        else: values['server_ms']=(after['exec_ms']-before['exec_ms'])/(after['calls']-before['calls'])
    if len(new)!=len(legacy['pods']) or any(v is None or not math.isfinite(v) for v in values.values()): good=False
    return dict(sequence=legacy['sequence'],t=current['monotonic'],seconds=legacy['seconds'],reliable=good,
                values=values,requests=diff('api_requests_total'),errors=diff('api_errors_total'),
                pg_cpu_cores=legacy['pg_cpu_cores'],pg_throttled_fraction=legacy['pg_throttled_fraction'])
