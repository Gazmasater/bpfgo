"""Recover only owned Stage12 resources after the recorded cleanup failure."""
import argparse,datetime,json,subprocess,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
parser=argparse.ArgumentParser();parser.add_argument('case',nargs='?',default='hold-kubernetes-1800',choices=['hold-kubernetes-1800','history-3','sham-2-sql_all','post-maintenance-kubernetes-default-1800'])
CASE=BASE/parser.parse_args().case;OWNER=BASE.name;NS='bpfgo-stage12'
assert CASE.resolve().parent==BASE.resolve()
assert json.loads((CASE/'cleanup.json').read_text())['ok'] is False
assert not (CASE/'cleanup-recovery.json').exists()
assert not any(not (p.parent/'cleanup.json').exists() for p in BASE.glob('*/assignment.json'))
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')
OUT=BASE/('cleanup-recovery-'+stamp);OUT.mkdir()
KUBE=['kubectl','--kubeconfig',str(ROOT.parent/'kind-go-lab/.kube/config-linux'),'-n',NS]
records=[]
def command(args,timeout=30):
    start=time.monotonic()
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        record=dict(args=args,returncode=value.returncode,stdout=value.stdout,stderr=value.stderr,seconds=time.monotonic()-start)
    except Exception as e:
        records.append(dict(args=args,error=repr(e),seconds=time.monotonic()-start));raise
    records.append(record)
    if value.returncode:raise RuntimeError(str(args[:5])+': '+value.stderr[-1500:])
    return value.stdout
try:
    namespace=json.loads(command(KUBE+['get','namespace',NS,'-o','json']))
    assert namespace['metadata']['labels']['stage12-owner']==OWNER
    (OUT/'namespace.json').write_text(json.dumps(namespace,indent=2)+'\n')
    prefix='s12-'+BASE.name[-6:]+'-'+CASE.name+'-'
    names=command(['docker','ps','-a','--filter','label=stage12-owner='+OWNER,'--filter','name='+prefix,'--format','{{.Names}}']).splitlines()
    for name in names:
        assert name in {prefix+'main',prefix+'warm',prefix+'probe'}
        value=json.loads(command(['docker','inspect',name]))[0]
        assert value['Config']['Labels']['stage12-owner']==OWNER
        (OUT/(name+'-before.json')).write_text(json.dumps(value,indent=2)+'\n')
        if value['State']['Running']:command(['docker','stop','-t','15',name],timeout=45)
        command(['docker','rm',name])
    for kind,name in (('deployment','api'),('service','postgres'),('pod','postgres')):
        raw=command(KUBE+['get',kind,name,'--ignore-not-found','-o','json'])
        if not raw.strip():continue
        value=json.loads(raw);assert value['metadata']['labels']['stage12-owner']==OWNER
        if kind=='pod':assert value['metadata']['uid']==json.loads((CASE/'postgres-before.json').read_text())['metadata']['uid']
        (OUT/(kind+'-'+name+'-before.json')).write_text(raw)
        if kind=='pod':
            for previous in (False,True):
                try:
                    log=command(KUBE+['logs','postgres','--timestamps=true']+(['--previous'] if previous else []))
                    (OUT/('postgres'+('-previous' if previous else '')+'.log')).write_text(log)
                except Exception as error:
                    (OUT/('postgres'+('-previous' if previous else '')+'-log-error.json')).write_text(json.dumps(dict(error=repr(error)))+'\n')
        command(KUBE+['delete',kind,name,'--wait=true','--timeout=120s'],timeout=130)
    deadline=time.monotonic()+120
    while True:
        pods=json.loads(command(KUBE+['get','pods','-o','json']))
        if not pods['items']:break
        if time.monotonic()>deadline:raise RuntimeError('Stage12 Pod deletion still pending')
        time.sleep(5)
    remaining=command(['docker','ps','-a','--filter','label=stage12-owner='+OWNER,'--filter','name='+prefix,'--format','{{.Names}}'])
    assert not remaining.strip(),remaining
    (OUT/'pods-after.json').write_text(json.dumps(pods,indent=2)+'\n')
    events=command(KUBE+['get','events','-o','json'])
    (OUT/'events-after.json').write_text(events)
    result=dict(ok=True,utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),evidence=OUT.name,
                original_cleanup_preserved=True,note='Only preverified Stage12-owned helpers, deployment and service were removed. Original go-lab and kindnet settings untouched. This does not certify measurement completeness.')
    (CASE/'cleanup-recovery.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
except Exception as e:
    (OUT/'failure.json').write_text(json.dumps(dict(error=repr(e)),indent=2)+'\n');raise
finally:
    (OUT/'commands.json').write_text(json.dumps(records,indent=2)+'\n')
