"""Recover the recorded Docker cleanup failure, with container identity checks."""
import datetime,json,subprocess,time
from stage12_summarize import BASE
from stage12_analyze import read

case=BASE/'post-maintenance-docker-default-1800';owner=BASE.name
assert read(case/'cleanup.json')['ok'] is False
assert not (case/'cleanup-recovery.json').exists()
assert not any(not (p.parent/'cleanup.json').exists() for p in BASE.glob('*/assignment.json'))
prefix='s12-'+BASE.name[-6:]+'-'+case.name+'-'
workloads=read(case/'api-before.json')+[read(case/'postgres-before.json')]
expected={v['Name'].lstrip('/'):v['Id'] for v in workloads}
helpers={prefix+role for role in ('main','warm','probe')}
out=BASE/('cleanup-recovery-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S'))
out.mkdir();records=[]

def command(args,timeout=45):
    started=time.monotonic()
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        records.append(dict(args=args,returncode=value.returncode,stdout=value.stdout,stderr=value.stderr,seconds=time.monotonic()-started))
    except Exception as error:
        records.append(dict(args=args,error=repr(error),seconds=time.monotonic()-started));raise
    if value.returncode:raise RuntimeError(str(args[:4])+': '+value.stderr[-1500:])
    return value.stdout

try:
    names=command(['docker','ps','-a','--filter','label=stage12-owner='+owner,'--filter','name='+prefix,'--format','{{.Names}}']).splitlines()
    for name in names:
        assert name in expected or name in helpers,name
        value=json.loads(command(['docker','inspect',name]))[0]
        assert value['Name'].lstrip('/')==name and value['Config']['Labels']['stage12-owner']==owner
        if name in expected:assert value['Id']==expected[name],'Original workload ID changed: '+name
        (out/(name+'-before.json')).write_text(json.dumps(value,indent=2)+'\n')
        if name in expected:
            try:
                result=subprocess.run(['docker','logs','--timestamps',name],capture_output=True,timeout=45)
                (out/('postgres.log' if name.endswith('-pg') else name+'.log')).write_bytes(result.stdout+result.stderr)
                records.append(dict(args=['docker','logs','--timestamps',name],returncode=result.returncode,bytes=len(result.stdout)+len(result.stderr)))
            except Exception as error:
                records.append(dict(args=['docker','logs','--timestamps',name],error=repr(error)))
        if value['State']['Running']:command(['docker','stop','-t','15',name],timeout=45)
        after=json.loads(command(['docker','inspect',name]))[0]
        assert after['Id']==value['Id'] and after['Config']['Labels']['stage12-owner']==owner and not after['State']['Running']
        (out/(name+'-after.json')).write_text(json.dumps(after,indent=2)+'\n')
        command(['docker','rm',name])
    remaining=command(['docker','ps','-a','--filter','label=stage12-owner='+owner,'--filter','name='+prefix,'--format','{{.Names}}'])
    assert not remaining.strip(),remaining
    result=dict(ok=True,utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),evidence=out.name,
        original_cleanup_preserved=True,removed_preverified_names=names,
        note='Only this failed case owned Docker containers were removed after label/name/ID verification. Volumes and all raw files retained. No Kubernetes resources or unrelated services changed. This does not certify main data completeness.')
    (case/'cleanup-recovery.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result),flush=True)
except Exception as error:
    (out/'failure.json').write_text(json.dumps(dict(error=repr(error)),indent=2)+'\n');raise
finally:
    (out/'commands.json').write_text(json.dumps(records,indent=2)+'\n')
