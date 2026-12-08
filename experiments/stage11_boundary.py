"""Predeclared capacity estimator. Freeze from the two calibration runs only."""
import argparse,hashlib,json,statistics as st,time
from pathlib import Path
from stage11_data import capacity,csvsave,read
def estimate(data):
    by={}
    for r in data:by.setdefault(r['run'],[]).append(r)
    bounds=[]
    for name,rs in by.items():
        lower=None;upper=None;confounded=False
        for r in rs:
            bad=r['success_fraction_of_demand']<.95 or r['error_fraction']>.01
            if bad:
                upper=r['rate'];confounded=r['scheduler_lag_ms']>50;break
            lower=r['rate']
        bounds.append(dict(run=name,lower_rps=lower,upper_rps=upper,
            midpoint_rps=(lower+upper)/2 if lower is not None and upper is not None else None,
            scheduling_confounded=confounded))
    usable=[b for b in bounds if b['midpoint_rps'] is not None and not b['scheduling_confounded']]
    return dict(bounds=bounds,capacity_rps=st.median(b['midpoint_rps'] for b in usable) if usable else None,
                lower_rps=min(b['lower_rps'] for b in usable) if usable else None,
                upper_rps=max(b['upper_rps'] for b in usable) if usable else None,
                identifiable=len(usable)==len(bounds) and bool(usable))
def freeze(base):
    plan=read(base/'stage11-plan.json');names=[j['name'] for j in plan['jobs'] if j['split']=='calibration']
    assert len(names)==2
    while not set(names)<=set(read(base/'completed.json')):time.sleep(3)
    data=[]
    for name in names:data+=capacity(base/name)
    result=estimate(data);result.update(calibration_runs=names,frozen_monotonic=time.monotonic())
    csvsave(base/'capacity-calibration.csv',data)
    p=base/'capacity-frozen.json'
    with p.open('x') as out:json.dump(result,out,indent=2);out.write('\n')
    print(json.dumps(result),flush=True)
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('base',type=Path);args=parser.parse_args()
    code=Path(__file__).read_bytes();(args.base/'boundary-method.py').write_bytes(code)
    (args.base/'boundary-method-freeze.json').write_text(json.dumps(dict(monotonic=time.monotonic(),sha256=hashlib.sha256(code).hexdigest()),indent=2)+'\n')
    freeze(args.base)
