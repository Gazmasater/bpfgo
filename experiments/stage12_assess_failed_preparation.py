"""Preserve a failed planned preparation without inventing a main observation."""
import datetime,hashlib,json
from stage12_analyze import read,rows
from stage12_summarize import BASE
from stage12_status import cleanup_complete

case=BASE/'sham-2-sql_all';path=case/'preparation-failure-assessment.json';assert not path.exists()
events=list(rows(case/'events.jsonl'));failure=read(case/'failure.json')
assert "'docker', 'create'" in failure['error'] and 'sham-2-sql_all-warm' in failure['error']
expected=read(case/'manifest.json');mismatches=[]
appends=read(case/'late-append-assessment.json')
assert appends['verified'] is True
extensions={r['path']:r for r in appends['files']}
for name,digest in expected.items():
    source=(case/name).resolve();assert source.is_relative_to(case.resolve())
    with source.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
    if actual!=digest:
        extension=extensions.get(name,{})
        assert extension.get('original_manifest_sha256')==digest and extension.get('final_sha256')==actual
        with source.open('rb') as f:prefix_digest=hashlib.sha256(f.read(extension['original_prefix_bytes'])).hexdigest()
        assert prefix_digest==digest
        mismatches.append(dict(path=name,expected=digest,actual=actual,verified_append_only=True))
checks=dict(no_main_launch=not any(e['event']=='load_launch' for e in events),
    no_main_data=not any((case/name).exists() for name in ('main-wrapped.jsonl','main-requests.jsonl','main-config.json')),
    raw_evidence_preserved=all(v['verified_append_only'] for v in mismatches),cleanup_complete=cleanup_complete(case))
assert all(checks.values()),dict(checks=checks,mismatches=mismatches)
result=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),main_observation_available=False,
    preparation_observed_failed=True,checks=checks,raw_manifest_files_checked=len(expected),
    original_full_manifest_match=not mismatches,verified_late_appends=mismatches,
    outcome='preparation_failed_before_light_warm_and_before_sql_intervention',
    reason='Docker create for the light-warm generator timed out after 60s. The assigned SQL-all intervention and main load never started. Original failure/cleanup/manifest preserved; ownership-checked cleanup subsequently succeeded. This is a planned attempt without a main result, not a successful or zero-error run. No replacement is made.',
    failure=failure['error'])
path.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
