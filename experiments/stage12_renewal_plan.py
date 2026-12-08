"""Freeze counterfactuals after the first measured five-minute renewal failure."""
import datetime,json,random
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
p=ROOT/'experiments/stage12-renewal-plan.json';assert not p.exists()
jobs=[dict(name='renewal-docker-no-lifetime-1800',environment='docker',pods=30,pg_cpu=.25,warm='sql_all',lifetime='0s',rates=[14.5],duration=1800,study='renewal_counterfactual'),
      dict(name='renewal-kubernetes-cpu1-1800',environment='kubernetes',pods=30,pg_cpu=1,warm='sql_all',rates=[14.5],duration=1800,study='renewal_counterfactual')]
random.Random(2026120604).shuffle(jobs)
plan=dict(created_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),seed=2026120604,
    trigger='Completed hold-docker-300: 288 healthy seconds followed by 12 SLO seconds, 120 MaxLifetimeClosed, 1.7207% cohort HTTP errors, no PG restart, host IO PSI max .57%, GC pause upper bound .02097s.',
    purpose='Two explicit 30-minute counterfactuals. Compare Docker lifetime=0 to planned Docker default lifetime at same .25 CPU; compare Kubernetes PG1 CPU to planned Kubernetes .25 CPU with the same default lifetime. Keep every failure; these are single long controls, not five independent replications.',jobs=jobs)
p.write_text(json.dumps(plan,indent=2)+'\n');(BASE/'renewal-preregistered.json').write_text(p.read_text());print(p)
