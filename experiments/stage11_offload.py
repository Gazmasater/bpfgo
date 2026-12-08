"""Remove only verified durable duplicates of Stage 11 node archives."""
import datetime,json,re,subprocess
from pathlib import Path
from stage10 import digest,append
from overload_live import ROOT,NODE,command

def offload_case(base,path,journal):
    assert re.fullmatch(r'live-\d{8}-\d{6}',base.name)
    assert re.fullmatch(r'(?:run|capacity|pilot)-\d{3}',path.name),path.name
    local=path/'wrapped-requests.jsonl'
    if not local.exists():local=path/'wrapped-requests.partial.jsonl'
    if not local.exists():return
    remote='/run/bpfgo-faults/'+base.name+'/'+path.name+'/archive/wrapped.jsonl'
    exists=subprocess.run(['docker','exec',NODE,'test','-f',remote]).returncode==0
    if not exists:return
    resolved=command('docker','exec',NODE,'readlink','-f',remote).strip()
    assert resolved==remote,'unexpected archive symlink'
    expected=digest(local);actual=command('docker','exec',NODE,'sha256sum',remote).split()[0]
    assert actual==expected,'archive differs from durable copy: '+remote
    record=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),remote=remote,local=local.relative_to(ROOT).as_posix(),
                bytes=local.stat().st_size,sha256=actual,verified=True)
    append(journal,dict(record,removed=False))
    command('docker','exec',NODE,'rm','--',remote)
    append(journal,dict(record,removed=True))

if __name__=='__main__':
    journal=ROOT/'experiments/results'/('stage11-offload-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')+'.jsonl')
    for base in sorted((ROOT/'experiments/results').glob('live-*')):
        if not (base/'stage11-plan.json').exists():continue
        for path in sorted(base.iterdir()):
            if path.is_dir() and re.fullmatch(r'(?:run|capacity|pilot)-\d{3}',path.name):
                offload_case(base,path,journal)
    print(journal,flush=True)
