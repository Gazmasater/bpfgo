"""Continue untouched planned experiments after explicit assessment and cleanup."""
import datetime,json,subprocess,sys
from pathlib import Path
from stage12_status import ready,verified_salvage
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
holds=json.loads((ROOT/'experiments/stage12-hold-plan.json').read_text())['jobs']
assert all(ready(BASE/j['name']) and (BASE/j['name']/'analysis/summary.json').exists() for j in holds)
assert verified_salvage(BASE/'hold-kubernetes-1800')
plans=('stage12-scale-plan.json','stage12-history-plan.json')
for plan in plans:
    for job in json.loads((ROOT/'experiments'/plan).read_text())['jobs']:
        assert not (BASE/job['name']).exists(),'Do not repeat or overwrite a planned condition'
record=BASE/'scale-history-continuation.json';assert not record.exists()
record.write_text(json.dumps(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    reason='Original coordinator stopped on a transport-finalization timeout. Complete 1800-second HTTP observations and raw hashes were verified, failed cleanup was recovered without changing original infrastructure. Existing failed records remain preserved.',plans=plans),indent=2)+'\n')
for plan in plans:
    subprocess.run([sys.executable,'-u','experiments/stage12_run.py','experiments/'+plan],cwd=ROOT,check=True)
    jobs=json.loads((ROOT/'experiments'/plan).read_text())['jobs']
    assert all(ready(BASE/j['name']) for j in jobs)
    subprocess.run([sys.executable,'-u','experiments/stage12_analyze.py',*[str(BASE/j['name']) for j in jobs]],cwd=ROOT,check=True)
print('SCALING_HISTORY_COMPLETE_AFTER_TRANSPORT_REVIEW',flush=True)
