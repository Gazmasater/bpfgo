"""Read-only verification of prior stages and Stage12 raw manifests, after measurements."""
import datetime,hashlib,json
from pathlib import Path
from stage12_analyze import read,csvsave
from stage12_summarize import ROOT,BASE
from stage12_status import cleanup_complete

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def prefix_sha(path,length):
    assert 0<=length<=path.stat().st_size
    result=hashlib.sha256();remaining=length
    with path.open('rb') as f:
        while remaining:
            block=f.read(min(1024*1024,remaining));assert block,'Prefix was truncated'
            result.update(block);remaining-=len(block)
    return result.hexdigest()

def main():
    active=[p.parent.name for p in BASE.glob('*/assignment.json') if not cleanup_complete(p.parent)]
    assert not active, 'Measurements still active: '+str(active)
    assert (BASE/'stop-windows-monitor').exists(), 'Stop monitoring only after all experiments are complete'
    checks=[];documented_appends=[]
    def check(group,root,expected,extensions=None):
        root=root.resolve()
        for relative,value in expected.items():
            path=(root/relative).resolve();assert path.is_relative_to(root)
            actual=sha(path) if path.is_file() else None
            label=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
            extension=(extensions or {}).get(relative)
            if extension:
                assert group.startswith('stage12_raw_') and extension['original_prefix_verified'] is True
                assert extension['original_manifest_sha256']==value
                prefix=prefix_sha(path,extension['original_prefix_bytes'])
                checks.append(dict(group=group,path=label,verification='retained_original_prefix',verified_bytes=extension['original_prefix_bytes'],expected=value,actual=prefix,ok=prefix==value))
                checks.append(dict(group=group,path=label,verification='separately_recorded_full_file_after_append',verified_bytes=path.stat().st_size,
                    expected=extension['final_sha256'],actual=actual,ok=actual==extension['final_sha256'] and path.stat().st_size==extension['final_bytes']))
                documented_appends.append({**extension,'path':label})
            else:checks.append(dict(group=group,path=label,verification='full_file',expected=value,actual=actual,ok=actual==value))
        print(json.dumps(dict(group=group,checked=len(expected),mismatches=sum(not x['ok'] for x in checks if x['group']==group))),flush=True)
    check('stage10_11_protected',ROOT,read(BASE/'protected-before.json'))
    check('stage10_sealed_raw',ROOT,read(ROOT/'experiments/results/stage11-stage10-audit/stage10-seal.json'))
    check('stage11_analysis',ROOT,read(ROOT/'experiments/results/live-20261205-212503/analysis/artifact-manifest.json'))
    for folder in ('live-20261205-212503','live-20261205-213252'):
        for manifest in sorted((ROOT/'experiments/results'/folder).glob('run-*/manifest.json')):
            check('stage11_raw_'+folder+'_'+manifest.parent.name,manifest.parent,read(manifest))
    for manifest in sorted(BASE.glob('*/manifest.json')):
        assessment=manifest.parent/'late-append-assessment.json';extensions={}
        if assessment.exists():
            extra=read(assessment);assert extra['verified'] is True
            extensions={r['path']:r for r in extra['files']}
            assert set(extensions)<=set(read(manifest))
        check('stage12_raw_'+manifest.parent.name,manifest.parent,read(manifest),extensions)
    check('original_application',ROOT.parent/'kind-go-lab/cmd/lab',read(BASE/'application-original-sha256.json'))
    out=BASE/'analysis';out.mkdir(exist_ok=True)
    csvsave(out/'integrity-checks.csv',checks)
    result=dict(checked_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),files_checked=len({x['path'] for x in checks}),checks_performed=len(checks),mismatches=[x for x in checks if not x['ok']],passed=all(x['ok'] for x in checks),
        documented_late_appends=documented_appends,
        interpretation='Protected stages require exact full-file hashes. Explicitly documented Stage12 collector tails are checked as the exact retained original prefix plus a separately recorded full-file hash; they are not reported as unchanged full files.')
    (out/'integrity.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result),flush=True)
    if not result['passed']:raise SystemExit(1)

if __name__=='__main__':main()
