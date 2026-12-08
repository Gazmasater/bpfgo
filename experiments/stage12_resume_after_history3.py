"""Continue after preserving complete main data and a censored recovery outcome."""
import hashlib,json
from pathlib import Path
from stage12_remaining import ROOT,BASE,now,run,quiet,series
from stage12_status import ready,verified_salvage,verified_failed_recovery

assert verified_failed_recovery(BASE/'history-2') and verified_salvage(BASE/'history-3')
assert all(ready(BASE/('history-'+str(i))) for i in range(4))
assert not (BASE/'history-4').exists()
record=BASE/'history3-technical-continuation.json';assert not record.exists()
record.write_text(json.dumps(dict(utc=now(),source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    reason='History-3 main verified; attached Docker CLI and cleanup stalled. Recovery was never attempted and is explicitly unknown. Ownership-checked cleanup restored an empty experiment namespace. No replacement or imputation of that outcome.',
    sequence=['history-4','analyze-all-five-history-main-records','old-levels','sham','paired-long','io-control','offline-finalization']),indent=2)+'\n')
original=ROOT/'experiments/stage12-history-plan.json';jobs=json.loads(original.read_text())['jobs']
plan=BASE/'history-final-continuation-plan.json';assert not plan.exists()
plan.write_text(json.dumps(dict(parent_plan=str(original),parent_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),jobs=jobs[4:]),indent=2)+'\n')
quiet('history-final-continuation');run('stage12_run.py',plan)
assert all(ready(BASE/j['name']) for j in jobs)
run('stage12_analyze.py',*[BASE/j['name'] for j in jobs]);run('stage12_summarize.py')
for label in ('old-levels','sham'):series(ROOT/'experiments'/f'stage12-{label}-plan.json',label)
paired=ROOT/'experiments/stage12-post-maintenance-paired-plan.json'
for index,job in enumerate(json.loads(paired.read_text())['jobs']):
    plan=BASE/f'paired-long-{index}-plan.json';assert not plan.exists()
    plan.write_text(json.dumps(dict(parent_plan=str(paired),parent_sha256=hashlib.sha256(paired.read_bytes()).hexdigest(),jobs=[job]),indent=2)+'\n')
    series(plan,f'paired-long-{index}')
quiet('io-control');run('stage12_after_renewal.py');run('stage12_finalize_data.py')
print('REMAINING_DATA_COMPLETE; SCIENTIFIC_REPORT_AND_FIGURES_REQUIRE_REVIEW',flush=True)
