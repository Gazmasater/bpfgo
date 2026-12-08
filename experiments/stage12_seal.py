"""Seal the finished research artifacts after final report and visual review."""
import datetime,hashlib,json,shutil
from pathlib import Path
from stage12_summarize import ROOT,BASE

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def main():
    qa=json.loads((BASE/'final-qa.json').read_text())
    assert qa['report_complete'] and qa['figures_reviewed'] and qa['links_checked']
    assert json.loads((BASE/'analysis/integrity.json').read_text())['passed']
    assert json.loads((BASE/'final-environment/summary.json').read_text())['stage12_active_workloads']==0
    output=BASE/'artifact-manifest.json';assert not output.exists(),'Never silently replace a completed scientific seal'
    snapshot=BASE/'final-source';snapshot.mkdir()
    paths=[p for p in (ROOT/'experiments').glob('stage12*') if p.is_file()]
    for path in paths:shutil.copyfile(path,snapshot/path.name)
    references={}
    for path in (ROOT/'STAGE12_REPORT.md',ROOT/'docs/stage12-measurement-semantics.md',ROOT/'docs/stage12-run-notes.md',ROOT/'docs/stage12-baseline-protocol.md'):
        shutil.copyfile(path,snapshot/path.name);references[str(path.relative_to(ROOT))]=sha(path)
    files={}
    for path in sorted(BASE.rglob('*')):
        if path.is_file() and path!=output:files[path.relative_to(BASE).as_posix()]=sha(path)
    result=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),sha256=files,repository_documents=references,
        note='All Stage12 artifacts, including failed attempts, raw observations, analysis and final source copies. This manifest excludes itself. Prior-stage integrity is independently recorded in analysis/integrity.json. Retained native/Docker PostgreSQL data locations are listed separately in final-environment; their full database directories are not included in this file seal.')
    output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(dict(path=str(output),files=len(files),manifest_sha256=sha(output))),flush=True)

if __name__=='__main__':main()
