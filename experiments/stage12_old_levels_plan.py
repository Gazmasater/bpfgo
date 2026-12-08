"""Predeclare tests of the other four Stage11 baseline rates, not a new capacity estimate."""
import datetime,json,random
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
path=ROOT/'experiments/stage12-old-levels-plan.json'
assert not path.exists(), 'Never overwrite a preregistered plan'
rng=random.Random(2026120602);jobs=[]
for repeat in range(2):
    batch=[]
    for total in (609,696,783,826.5):
        for cpu in (.25,1):
            batch.append(dict(name=f'oldlevel-{repeat}-{str(total).replace(".","p")}-cpu{str(cpu).replace(".","p")}',
                environment='kubernetes',pods=30,pg_cpu=cpu,warm='sql_all',rates=[total/30],duration=120,
                repeat=repeat,study='old_baseline_levels'))
    rng.shuffle(batch);jobs.extend(batch)
plan=dict(created_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),seed=2026120602,
    purpose='Two repeats of every remaining Stage11 load fraction with full SQL warm at .25 and 1 PG CPU. Determine whether cold state alone suffices to explain all five old baseline levels. Exploratory short holds; no claim of stationary capacity.',jobs=jobs)
path.write_text(json.dumps(plan,indent=2)+'\n')
base=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
(base/'old-levels-preregistered.json').write_text(path.read_text())
print(path)
