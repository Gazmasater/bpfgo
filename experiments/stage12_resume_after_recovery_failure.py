"""Continue declared conditions without replacing history-2's negative reset outcome."""
import hashlib,json
from stage12_remaining import ROOT,BASE,now,run,quiet,series
from stage12_status import ready,verified_failed_recovery

assert verified_failed_recovery(BASE/'history-2')
assert all(ready(BASE/('history-'+str(i))) for i in range(3))
record=BASE/'recovery-failure-continuation.json';assert not record.exists()
record.write_text(json.dumps(dict(utc=now(),source_sha256=hashlib.sha256(__import__('pathlib').Path(__file__).read_bytes()).hexdigest(),
    reason='History-2 main measurements verified; declared recovery failed with SQL warm HTTP503. Retain the negative outcome as repeat 3 of 5; do not replace it.',
    measurement_change='Future recovery warm command RuntimeErrors are recorded as recovery-failure.json, followed by final diagnostics/log capture. Load rates, durations, pause, warm calls and health thresholds are unchanged. No retry of a failed warm is introduced.',
    sequence=['history-3','history-4','analyze-all-five-history-outcomes','old-levels','sham','paired-long','io-control','offline-finalization']),indent=2)+'\n')
original=ROOT/'experiments/stage12-history-plan.json'
jobs=json.loads(original.read_text())['jobs']
plan=BASE/'history-continuation-plan.json';assert not plan.exists()
plan.write_text(json.dumps(dict(parent_plan=str(original),parent_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),jobs=jobs[3:]),indent=2)+'\n')
quiet('history-continuation')
assert all(not (BASE/j['name']).exists() for j in jobs[3:])
run('stage12_run.py',plan)
assert all(ready(BASE/j['name']) for j in jobs)
run('stage12_analyze.py',*[BASE/j['name'] for j in jobs])
run('stage12_summarize.py')
for label in ('old-levels','sham'):series(ROOT/'experiments'/f'stage12-{label}-plan.json',label)
paired=ROOT/'experiments/stage12-post-maintenance-paired-plan.json'
for index,job in enumerate(json.loads(paired.read_text())['jobs']):
    plan=BASE/f'paired-long-{index}-plan.json';assert not plan.exists()
    plan.write_text(json.dumps(dict(parent_plan=str(paired),parent_sha256=hashlib.sha256(paired.read_bytes()).hexdigest(),jobs=[job]),indent=2)+'\n')
    series(plan,f'paired-long-{index}')
quiet('io-control');run('stage12_after_renewal.py')
run('stage12_finalize_data.py')
print('REMAINING_DATA_COMPLETE; SCIENTIFIC_REPORT_AND_FIGURES_REQUIRE_REVIEW',flush=True)
