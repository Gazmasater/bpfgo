"""Continue only the two remaining conditions after verifying the original reference."""
import hashlib, json
from pathlib import Path
from stage12_remaining import ROOT, BASE, now, run, quiet, series
from stage12_status import ready, verified_salvage, cleanup_complete

paired = ROOT / 'experiments/stage12-post-maintenance-paired-plan.json'
jobs = json.loads(paired.read_text())['jobs']
case = BASE / 'post-maintenance-kubernetes-default-1800'
assert jobs[2]['name'] == case.name and verified_salvage(case)
assert all(ready(BASE / job['name']) for job in jobs[:3])
assert all(cleanup_complete(path.parent) for path in BASE.glob('*/assignment.json'))
assert len(jobs) == 4 and not (BASE / jobs[3]['name']).exists()
record = BASE / 'kube-reference-continuation.json'
assert not record.exists()
record.write_text(json.dumps(dict(
    utc=now(), source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    reason='The originally assigned Kubernetes reference completed its full HTTP schedule and exited zero. Docker attach and cleanup failed during host/control-plane stalls. All target sequences and original full-file hashes were verified; ownership-checked cleanup succeeded. Preserve the measured outcome and original failures; no replacement run.',
    sequence=['analyze-original-kubernetes-reference', 'remaining-kubernetes-cpu-control', 'io-control', 'offline-finalization'],
), indent=2) + '\n')
run('stage12_analyze.py', case)
run('stage12_summarize.py')
plan = BASE / 'paired-long-3-plan.json'
assert not plan.exists()
plan.write_text(json.dumps(dict(parent_plan=str(paired), parent_sha256=hashlib.sha256(paired.read_bytes()).hexdigest(), jobs=[jobs[3]]), indent=2) + '\n')
series(plan, 'paired-long-3')
quiet('io-control')
run('stage12_after_renewal.py')
run('stage12_finalize_data.py')
print('REMAINING_DATA_COMPLETE; SCIENTIFIC_REPORT_AND_FIGURES_REQUIRE_REVIEW', flush=True)
