"""Wait for the declared serial measurements, then perform uniform offline analysis."""
import datetime,json,subprocess,sys,time
from pathlib import Path
from stage12_status import ready,settled,cleanup_complete,unresolved_failure,verified_salvage,verified_preparation_failure
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
plans=('confirm','hold','scale','history','old-levels','sham','renewal','post-maintenance','io-control')
jobs=[]
for plan in plans:
    for j in json.loads((ROOT/'experiments'/('stage12-'+plan+'-plan.json')).read_text())['jobs']:
        if j['name']=='contrast-1-2':j=dict(j,name='contrast-1-2-retry1')
        jobs.append(j)
deadline=time.monotonic()+43200
while True:
    failed=[j['name'] for j in jobs if unresolved_failure(BASE/j['name'])]
    if failed:raise RuntimeError('A declared measurement failed; preserve it and review before finalization: '+str(failed))
    if all(settled(BASE/j['name']) and
           (verified_preparation_failure(BASE/j['name']) or (BASE/j['name']/'analysis/summary.json').exists()) for j in jobs):break
    if time.monotonic()>deadline:raise RuntimeError('Finalization wait exceeded twelve hours')
    time.sleep(15)
assert all(cleanup_complete(BASE/j['name']) for j in jobs)
active=[p.parent.name for p in BASE.glob('*/assignment.json') if not cleanup_complete(p.parent)]
assert not active,active
# The last per-series analyzer writes additional evidence after its summary.
time.sleep(20)
(BASE/'stop-windows-monitor').write_text(datetime.datetime.now(datetime.timezone.utc).isoformat()+'\n')
time.sleep(20)
cases=[p.parent for p in sorted(BASE.glob('*/assignment.json')) if ready(p.parent)]
def run(script,*args):subprocess.run([sys.executable,'-u','experiments/'+script,*map(str,args)],cwd=ROOT,check=True)
run('stage12_controlplane_snapshot.py')
run('stage12_etcd_snapshot.py')
run('stage12_analyze.py',*cases)
run('stage12_summarize.py')
run('stage12_mechanisms.py')
run('stage12_diagnostic_evidence.py')
run('stage12_resource_audit.py')
run('stage12_host_analysis.py')
run('stage12_baseline_comparison.py')
run('stage12_scope_analysis.py')
run('stage12_etcd_analysis.py')
run('stage12_controlplane_analysis.py')
run('stage12_history_comparison.py')
run('stage12_study_summary.py')
run('stage12_baseline_admission.py')
run('stage12_preparation_analysis.py')
run('stage12_network_analysis.py')
run('stage12_verify.py')
(BASE/'offline-analysis-complete.json').write_text(json.dumps(dict(
    utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),declared_conditions=len(jobs),completed_including_pilots=len(cases),salvaged_observations=sum(verified_salvage(c) for c in cases),
    declared_attempts_without_main_observation=sum(verified_preparation_failure(BASE/j['name']) for j in jobs),
    report_complete=False,figures_reviewed=False,note='Offline data processing complete. Final scientific interpretation, figures, environment cleanup verification and STAGE12_REPORT.md still require review.'),indent=2)+'\n')
print('OFFLINE_DATA_COMPLETE; REPORT_AND_FIGURES_STILL_REQUIRE_REVIEW',flush=True)
