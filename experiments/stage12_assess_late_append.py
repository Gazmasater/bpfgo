"""Verify retained original prefixes after an explicitly failed collector cleanup."""
import datetime,hashlib,json
from stage12_analyze import read
from stage12_summarize import BASE
from stage12_status import cleanup_complete

case=BASE/'sham-2-sql_all';output=case/'late-append-assessment.json';assert not output.exists()
assert cleanup_complete(case) and read(case/'cleanup.json')['ok'] is False
records=[]
for name,expected in read(case/'manifest.json').items():
    path=(case/name).resolve();assert path.is_relative_to(case.resolve())
    initial=path.stat()
    with path.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
    if actual==expected:continue
    assert name in ('diagnostics.jsonl','probe.stderr'),'Unexpected changed artifact: '+name
    digest=hashlib.sha256();size=0;prefix_size=0 if digest.hexdigest()==expected else None
    if prefix_size is None:
        with path.open('rb') as f:
            for line in f:
                digest.update(line);size+=len(line)
                if digest.hexdigest()==expected:prefix_size=size;break
    assert prefix_size is not None,'The original hash does not match a complete retained line-prefix: '+name
    final=path.stat();assert (initial.st_size,initial.st_mtime_ns)==(final.st_size,final.st_mtime_ns),'File still changing'
    assert prefix_size<final.st_size
    records.append(dict(path=name,original_manifest_sha256=expected,original_prefix_bytes=prefix_size,
        final_bytes=final.st_size,appended_bytes=final.st_size-prefix_size,final_sha256=actual,
        original_prefix_verified=True))
result=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),verified=True,files=records,
    scope='The failed stop/attach cleanup allowed collector output to append after the original manifest was calculated. Original manifest and full raw files are unchanged by this assessment. Every old hash is verified against the exact retained prefix; the additional tail has a separate full-file hash. This does not turn the failed preparation into a main observation.')
output.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
