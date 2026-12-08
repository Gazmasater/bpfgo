"""Continue the original sequence without replacing an unobserved planned run."""
import hashlib,json
from pathlib import Path
from stage12_remaining import ROOT,BASE,now,run,quiet,series
from stage12_status import ready,settled,verified_preparation_failure

original=ROOT/'experiments/stage12-sham-plan.json';jobs=json.loads(original.read_text())['jobs']
assert all(ready(BASE/j['name']) for j in jobs[:5])
assert jobs[5]['name']=='sham-2-sql_all' and verified_preparation_failure(BASE/jobs[5]['name'])
assert all(not (BASE/j['name']).exists() for j in jobs[6:])
record=BASE/'sham-preparation-continuation.json';assert not record.exists()
record.write_text(json.dumps(dict(utc=now(),source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    reason='A Docker-create preparation timeout prevented the assigned SQL intervention and main observation in sham-2-sql_all. Ownership-checked cleanup succeeded. Retain the failed planned attempt and all nine other planned outcomes; no replacement, no imputation of HTTP performance.',
    extra_gate='The continuation receives a new 60s host quiet gate after technical failure; original sequence and workload settings unchanged.',
    sequence=['remaining-four-sham','paired-long','io-control','offline-finalization']),indent=2)+'\n')
plan=BASE/'sham-continuation-plan.json';assert not plan.exists()
plan.write_text(json.dumps(dict(parent_plan=str(original),parent_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),jobs=jobs[6:]),indent=2)+'\n')
series(plan,'sham-after-preparation-failure')
assert all(settled(BASE/j['name']) for j in jobs)
run('stage12_analyze.py',*[BASE/j['name'] for j in jobs if ready(BASE/j['name'])])
run('stage12_summarize.py');run('stage12_baseline_admission.py')
paired=ROOT/'experiments/stage12-post-maintenance-paired-plan.json'
for index,job in enumerate(json.loads(paired.read_text())['jobs']):
    plan=BASE/f'paired-long-{index}-plan.json';assert not plan.exists()
    plan.write_text(json.dumps(dict(parent_plan=str(paired),parent_sha256=hashlib.sha256(paired.read_bytes()).hexdigest(),jobs=[job]),indent=2)+'\n')
    series(plan,f'paired-long-{index}')
quiet('io-control');run('stage12_after_renewal.py');run('stage12_finalize_data.py')
print('REMAINING_DATA_COMPLETE; SCIENTIFIC_REPORT_AND_FIGURES_REQUIRE_REVIEW',flush=True)
