"""Freeze confirmatory contrasts and required duration/scaling panels after discovery pilots."""
import json,random
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
rng=random.Random(20261206)
def write(name,jobs,purpose):
    p=ROOT/'experiments'/name
    if p.exists():raise RuntimeError('Plan already exists: '+name)
    p.write_text(json.dumps(dict(seed=20261206,purpose=purpose,jobs=jobs),indent=2)+'\n')
def case(name,env='kubernetes',pods=30,cpu=.25,warm='sql_all',duration=120,rate=14.5,**kwargs):
    return dict(name=name,environment=env,pods=pods,pg_cpu=cpu,warm=warm,rates=[rate],duration=duration,**kwargs)
jobs=[]
for repeat in range(5):
    conditions=['pool_only','sql_all'];rng.shuffle(conditions)
    for warm in conditions:jobs.append(case(f'confirm-{repeat}-{warm}',warm=warm,repeat=repeat,study='warm_confirmation'))
for repeat in range(2):
    conditions=[dict(warm='pool_only',liveness=False,study='liveness'),dict(warm='pool_only',legacy_sampler=True,study='observer'),dict(warm='sql_all',legacy_sampler=True,study='observer'),dict(warm='pool_only',cpu=1,study='cpu')]
    rng.shuffle(conditions)
    for i,c in enumerate(conditions):jobs.append(case(f'contrast-{repeat}-{i}',repeat=repeat,**c))
write('stage12-confirm-plan.json',jobs,'Independent warm/cold repetitions and CPU, liveness, observer contrasts. Frozen after pilot-003..005.')
jobs=[]
for repeat in range(2):
    conditions=[(n,axis) for n in (1,3,5,10,20,30) for axis in ('fixed_total','fixed_per_pod')];rng.shuffle(conditions)
    for n,axis in conditions:jobs.append(case(f'scale-{repeat}-{n:02}-{axis}',pods=n,duration=60,rate=435/n if axis=='fixed_total' else 14.5,repeat=repeat,study='pod_scaling',load_axis=axis))
write('stage12-scale-plan.json',jobs,'Identical CPU/memory quota per API process and PG=.25 CPU; separate fixed total 435 RPS and fixed 14.5 RPS per API; two independent repeats.')
jobs=[]
for duration in (300,900,1800):
    environments=['linux','docker','kubernetes'];rng.shuffle(environments)
    for env in environments:jobs.append(case(f'hold-{env}-{duration}',env=env,duration=duration,study='long_constant'))
write('stage12-hold-plan.json',jobs,'Actual independent 5,15,30 minute holds in each environment; same 30 API, PG=.25 CPU, SQL warm, 435 RPS; no extrapolation from shorter runs.')
