"""Verify a completed HTTP cohort after Docker attach and cleanup timed out."""
import collections,datetime,hashlib,json
from stage12_summarize import BASE
from stage12_analyze import read,rows

case=BASE/'post-maintenance-docker-default-1800';output=case/'salvage-assessment.json'
assert not output.exists()
job=read(case/'assignment.json');failure=read(case/'failure.json')
assert job['duration']==1800 and job['study']=='post_maintenance_reference' and job['rates']==[14.5]
assert 'bounded load failed to finish' in failure['error']
recovery=read(case/'cleanup-recovery.json');assert recovery['ok']
state=read(case/('s12-'+BASE.name[-6:]+'-'+case.name+'-main-final.json'))[0]
assert state['Config']['Labels']['stage12-owner']==BASE.name
assert state['State']['ExitCode']==0 and not state['State']['Running'] and not state['State']['OOMKilled']
command=state['Config']['Cmd']
assert command[command.index('-duration')+1]=='1800s'
assert command[command.index('-rps')+1]=='14.5'
targets={v['pod_uid']:v['pod'] for v in read(case/'main-config.json')}
assert len(targets)==job['pods']==30
sequences=collections.defaultdict(dict);counts=collections.Counter();latest=0;head=None
for wrapper in rows(case/'main-wrapped.jsonl'):
    if wrapper['kind']=='clock_start':assert head is None;head=wrapper;continue
    assert wrapper['kind']=='request'
    value=json.loads(wrapper['line']);uid=value['pod_uid'];sequence=value['sequence']
    assert uid in targets and value['pod']==targets[uid] and sequence not in sequences[uid]
    sequences[uid][sequence]=value['scheduled_elapsed_seconds'];latest=max(latest,value['elapsed_seconds'])
    counts['records']+=1;counts['dropped']+=int(value.get('error')=='scheduler_dropped')
    counts['http_errors']+=int(value.get('error')!='scheduler_dropped' and (bool(value.get('error')) or value['status']!=200))
assert set(sequences)==set(targets)
interval=int(1e9/job['rates'][0])/1e9;evidence=[]
for uid,values in sequences.items():
    last=max(values);assert min(values)==1 and len(values)==last
    previous=0
    for i in range(1,last+1):
        assert abs(values[i]-previous-interval)<1e-6,(uid,i,values[i]-previous)
        previous=values[i]
    assert job['duration']-1<=previous<=job['duration']+.1,(uid,previous)
    evidence.append(dict(uid=uid,pod=targets[uid],records=last,last_scheduled_s=previous))
assert job['duration']-1<=latest<=job['duration']+15,latest
assert head['driver_sha256']==read(case/'build.json')['binaries']['load']
checked=[]
for name,expected in read(case/'manifest.json').items():
    path=(case/name).resolve();assert path.is_relative_to(case.resolve())
    with path.open('rb') as source:actual=hashlib.file_digest(source,'sha256').hexdigest()
    assert actual==expected,'Original full-file manifest mismatch: '+name
    checked.append(name)
result=dict(assessment_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),valid_observation=True,
    orchestration_complete=False,original_failure_preserved=True,
    checks=dict(driver_exit_zero=True,full_duration=True,contiguous_sequences=True,raw_manifest_verified=True,cleanup_recovered=True),
    counts=dict(counts),max_completion_elapsed_s=latest,targets=evidence,raw_files_checked=checked,
    driver_state=state['State'],driver_arguments=command,
    reason='The unchanged generator completed the configured 1800s schedule for all thirty targets and exited zero. Docker attach failed to return within the controller bound; cleanup then timed out for five owned containers. Their identity-checked cleanup succeeded. The original full-file manifest matches.',
    limits='Original failure and cleanup failure remain preserved. A normal containers-after snapshot and full end-of-run log capture were not reached. Supplemental cleanup snapshots/logs exist; diagnostic gaps and missing normal final state stay explicit. This is the original planned observation, not a replacement run.')
output.write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({key:result[key] for key in ('valid_observation','counts','max_completion_elapsed_s')}),flush=True)
