"""Persistent saturation estimator, frozen before fresh-state validation."""
import argparse,hashlib,json,statistics as st,time
from pathlib import Path
from stage11_data import capacity,csvsave,read
def estimate(data):
    by={}
    for r in data:by.setdefault(r['run'],[]).append(r)
    bounds=[]
    for name,rs in by.items():
        failures=[r['success_fraction_of_demand']<.95 or r['error_fraction']>.01 for r in rs]
        first=next((i for i in range(len(rs)-1) if failures[i] and failures[i+1]),None)
        lower=None;upper=None;confounded=False
        if first is not None:
            passed=[r['rate'] for i,r in enumerate(rs[:first]) if not failures[i]]
            lower=max(passed) if passed else None;upper=rs[first]['rate'];confounded=rs[first]['scheduler_lag_ms']>50
        else:
            passed=[r['rate'] for i,r in enumerate(rs) if not failures[i]];lower=max(passed) if passed else None
        bounds.append(dict(run=name,lower_rps=lower,upper_rps=upper,
            midpoint_rps=(lower+upper)/2 if lower is not None and upper is not None else None,
            scheduling_confounded=confounded,isolated_failed_steps=sum(failures[i] and (i+1==len(rs) or not failures[i+1]) and (i==0 or not failures[i-1]) for i in range(len(rs)))))
    usable=[b for b in bounds if b['midpoint_rps'] is not None and not b['scheduling_confounded']]
    return dict(method='v2: two consecutive failed steady plateaus; fresh PostgreSQL Pod each run',bounds=bounds,
        capacity_rps=st.median(b['midpoint_rps'] for b in usable) if usable else None,
        lower_rps=min(b['lower_rps'] for b in usable) if usable else None,upper_rps=max(b['upper_rps'] for b in usable) if usable else None,
        identifiable=len(usable)==len(bounds) and bool(usable))
def freeze(base):
    names=[j['name'] for j in read(base/'stage11-plan.json')['jobs'] if j['split']=='calibration']
    assert len(names)==2
    while not set(names)<=set(read(base/'completed.json')):time.sleep(3)
    data=[]
    for name in names:data+=capacity(base/name)
    result=estimate(data);result.update(calibration_runs=names,frozen_monotonic=time.monotonic())
    csvsave(base/'capacity-calibration.csv',data)
    with (base/'capacity-frozen.json').open('x') as out:json.dump(result,out,indent=2);out.write('\n')
    print(json.dumps(result),flush=True)
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('base',type=Path);args=parser.parse_args()
    code=Path(__file__).read_bytes();(args.base/'boundary-v2-method.py').write_bytes(code)
    (args.base/'boundary-v2-method-freeze.json').write_text(json.dumps(dict(monotonic=time.monotonic(),sha256=hashlib.sha256(code).hexdigest()),indent=2)+'\n')
    freeze(args.base)
