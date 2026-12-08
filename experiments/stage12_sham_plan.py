"""Control the extra quiet time introduced by SQL warming; do not assume why it works."""
import datetime,json,random
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
path=ROOT/'experiments/stage12-sham-plan.json';assert not path.exists()
rng=random.Random(2026120603);jobs=[]
for repeat in range(5):
    pair=[]
    for warm in ('pool_wait','sql_all'):
        j=dict(name=f'sham-{repeat}-{warm}',environment='kubernetes',pods=30,pg_cpu=.25,warm=warm,
               rates=[14.5],duration=120,repeat=repeat,study='warm_sham_confirmation')
        if warm=='pool_wait':j['warm_wait_seconds']=3.4
        pair.append(j)
    rng.shuffle(pair);jobs+=pair
plan=dict(created_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),seed=2026120603,
    purpose='SQL warming took 3.240-3.388 monotonic seconds in the five original warm confirmations. Independent randomized pairs compare SQL warm with an additional 3.4-second quiet wait after identical pool opening. This tests the quiet-time confound; no forecast training.',jobs=jobs)
path.write_text(json.dumps(plan,indent=2)+'\n');(BASE/'sham-preregistered.json').write_text(path.read_text());print(path)
