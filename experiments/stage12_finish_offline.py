"""Resume only derived processing after the documented resource-audit failure."""
import datetime
import json
import subprocess
import sys
from stage12_summarize import ROOT, BASE
from stage12_status import ready, cleanup_complete, verified_salvage, verified_preparation_failure


def main():
    summary = json.loads((BASE / 'analysis/summary.json').read_text(encoding='utf-8-sig'))
    assert summary['completed_analyzed'] == 91
    cases = [p.parent for p in sorted(BASE.glob('*/assignment.json')) if ready(p.parent)]
    assert len(cases) == 91 and all(cleanup_complete(p.parent) for p in BASE.glob('*/assignment.json'))
    assert (BASE / 'stop-windows-monitor').exists()
    # HTTP/diagnostics and mechanism tables were uniformly recalculated already.
    for script in ('resource_audit', 'host_analysis', 'baseline_comparison', 'scope_analysis',
                   'etcd_analysis', 'controlplane_analysis', 'history_comparison', 'study_summary',
                   'baseline_admission', 'preparation_analysis', 'network_analysis', 'verify'):
        subprocess.run([sys.executable, '-u', str(ROOT / 'experiments' / ('stage12_' + script + '.py'))],
                       cwd=ROOT, check=True)
    plans = ('confirm','hold','scale','history','old-levels','sham','renewal','post-maintenance','io-control')
    jobs = []
    for plan in plans:
        jobs.extend(json.loads((ROOT / 'experiments' / ('stage12-' + plan + '-plan.json')).read_text())['jobs'])
    result = dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        declared_conditions=len(jobs), completed_including_pilots=len(cases),
        salvaged_observations=sum(verified_salvage(c) for c in cases),
        declared_attempts_without_main_observation=sum(verified_preparation_failure(BASE / j['name']) for j in jobs),
        resumed_after='Per-case build.json absent in pilot-003/004/005; provenance remains unknown, cgroup evidence retained.',
        report_complete=False, figures_reviewed=False,
        note='Uniform offline data processing complete. Final scientific interpretation, figures, environment cleanup verification and report still require final review.')
    (BASE / 'offline-analysis-complete.json').write_text(json.dumps(result, indent=2) + '\n')
    print('OFFLINE_DATA_COMPLETE; REPORT_AND_FIGURES_STILL_REQUIRE_REVIEW', flush=True)


if __name__ == '__main__':
    main()
