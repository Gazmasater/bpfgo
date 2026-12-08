"""Generate and freeze a whole-run split from calibration capacity only."""
import json,random
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def make(capacity_file):
    boundary=json.loads((ROOT/capacity_file).read_text());cap=boundary['capacity_rps']
    if not boundary['identifiable'] or cap is None:raise ValueError('capacity unidentified')
    # Predeclared small forcing: 1% and 2% of the calibration midpoint.
    # At the highest baseline this reaches 97% of the midpoint; uncertainty
    # in the boundary is retained, not used to pretend all pulses are subcritical.
    max_pulse=.02*cap
    rng=random.Random(20261227);jobs=[]
    # Independent duration check; never used to refit the frozen capacity/model.
    duration_jobs=[(rep,fraction) for rep in range(2) for fraction in (.9,1.)]
    rng.shuffle(duration_jobs)
    for rep,fraction in duration_jobs:
        jobs.append(dict(split='duration_validation',scenario='duration',repeat=rep,fraction=fraction,base_rps=cap*fraction,
            rates=[4,cap*fraction/30,cap*fraction/30,cap*fraction/30,cap*fraction/30,cap*fraction/30],
            step_seconds=20,duration_seconds=120))
    for split,repeats in [('calibration',2),('test',5)]:
        block=[]
        for rep in range(repeats):
            for fraction in (.5,.7,.8,.9,.95):
                base=cap*fraction;amps=[.5*max_pulse/base,max_pulse/base];rng.shuffle(amps)
                rates=[]
                for t in range(0,110,2):
                    amplitude=amps[0] if 30<=t<38 else amps[1] if 70<=t<78 else 0
                    rates.append(round(base*(1+amplitude)/30,8))
                block.append(dict(split=split,scenario='pulse',repeat=rep,fraction=fraction,base_rps=base,
                    rates=rates,step_seconds=2,duration_seconds=110,
                    pulses=[dict(on=30,off=38,end=70,fraction=amps[0]),dict(on=70,off=78,end=110,fraction=amps[1])]))
            for scenario in ('load','sql','tcp','control'):
                duration=90 if scenario=='control' else 150
                base=cap*(.5 if scenario=='load' else .7)
                rates=[]
                for t in range(0,duration,2):
                    factor=.5+.6*min(1,max(0,(t-30)/90)) if scenario=='load' and t<138 else base/cap
                    rates.append(round(cap*factor/30,8))
                actions=[]
                if scenario in ('sql','tcp'):
                    actions=[dict(at=30+4*k,**{scenario+'_ms':10*k}) for k in range(1,25)]+[dict(at=138)]
                block.append(dict(split=split,scenario=scenario,repeat=rep,base_rps=base,rates=rates,
                    step_seconds=2,duration_seconds=duration,actions=actions))
        rng.shuffle(block);jobs+=block
    for i,j in enumerate(jobs):j['name']=f'run-{i:03d}'
    return dict(role='main',pg_cpu_limit='250m',direct_transport=True,prewarm_all_connections=True,reset_postgres_each_case=True,
        sample_seconds=1,forecast=True,capacity_file=capacity_file,capacity_rps=cap,pulse_amplitudes_rps=[.5*max_pulse,max_pulse],seed=20261227,
        primary_prediction_cases=['load','sql','tcp'],primary_useful_lead_seconds=[10,30],primary_extrapolation_seconds=20,
        false_alarm_denominator='all scorable alert episodes; useful/late/reactive/false also reported separately',
        test_repeats=5,calibration_repeats=2,jobs=jobs)
if __name__=='__main__':
    import sys
    plan=make(sys.argv[1]);p=ROOT/'experiments/stage11-main-plan.json'
    with p.open('x') as out:json.dump(plan,out,indent=2);out.write('\n')
    print(p, len(plan['jobs']), 'cases')
