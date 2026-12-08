"""Continue the frozen sequence after verifying the original failed Docker observation."""
import hashlib,json
from pathlib import Path
from stage12_remaining import ROOT,BASE,now,run,quiet,series
from stage12_status import ready,verified_salvage,cleanup_complete

paired=ROOT/'experiments/stage12-post-maintenance-paired-plan.json'
jobs=json.loads(paired.read_text())['jobs']
case=BASE/'post-maintenance-docker-default-1800'
assert jobs[1]['name']==case.name and verified_salvage(case)
assert all(ready(BASE/j['name']) for j in jobs[:2])
assert all(cleanup_complete(p.parent) for p in BASE.glob('*/assignment.json'))
assert all(not (BASE/j['name']).exists() for j in jobs[2:])
record=BASE/'docker-reference-continuation.json';assert not record.exists()
record.write_text(json.dumps(dict(utc=now(),source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    reason='The originally assigned Docker reference completed its 1800s HTTP schedule and exited zero. Docker attach and five cleanup commands timed out. Full raw hashes and all target sequences were verified, and ownership-checked cleanup succeeded. Keep the failed orchestration and the original measured outcome; no replacement run.',
    sequence=['analyze-original-docker-reference','remaining-kubernetes-pair','io-control','offline-finalization']),indent=2)+'\n')
run('stage12_analyze.py',case);run('stage12_summarize.py')
for index,job in enumerate(jobs[2:],start=2):
    plan=BASE/f'paired-long-{index}-plan.json';assert not plan.exists()
    plan.write_text(json.dumps(dict(parent_plan=str(paired),parent_sha256=hashlib.sha256(paired.read_bytes()).hexdigest(),jobs=[job]),indent=2)+'\n')
    series(plan,f'paired-long-{index}')
quiet('io-control');run('stage12_after_renewal.py');run('stage12_finalize_data.py')
print('REMAINING_DATA_COMPLETE; SCIENTIFIC_REPORT_AND_FIGURES_REQUIRE_REVIEW',flush=True)
