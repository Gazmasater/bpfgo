"""Retain complete main data with a technically unavailable recovery observation."""
import collections,datetime,hashlib,json
from stage12_summarize import BASE
from stage12_analyze import read,rows

case=BASE/'history-3';output=case/'salvage-assessment.json';assert not output.exists()
job=read(case/'assignment.json');failure=read(case/'failure.json')
assert job['duration']==360 and job['study']=='hysteresis_recovery'
assert 'bounded load failed to finish' in failure['error']
recovery=read(case/'cleanup-recovery.json');assert recovery['ok']
state=read(BASE/recovery['evidence']/('s12-'+BASE.name[-6:]+'-history-3-main-before.json'))
assert state['Config']['Labels']['stage12-owner']==BASE.name
assert state['State']['ExitCode']==0 and not state['State']['Running'] and not state['State']['OOMKilled']
assert not (case/'recovery-complete.json').exists() and not (case/'recovery-wrapped.jsonl').exists()
events=list(rows(case/'events.jsonl'));assert not any(e['event']=='recovery_quiet_started' for e in events)
targets={v['pod_uid']:v['pod'] for v in read(case/'main-config.json')}
assert len(targets)==job['pods']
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
intervals=[int(1e9/rate)/1e9 for rate in job['rates']];evidence=[]
for uid,values in sequences.items():
    last=max(values);assert min(values)==1 and len(values)==last
    previous=0
    for i in range(1,last+1):
        delta=values[i]-previous;assert any(abs(delta-step)<1e-6 for step in intervals),(uid,i,delta)
        previous=values[i]
    assert job['duration']-1<=previous<=job['duration']+.1,(uid,previous)
    evidence.append(dict(uid=uid,pod=targets[uid],records=last,last_scheduled_s=previous))
assert job['duration']<=latest<=job['duration']+15,latest
assert head['driver_sha256']==read(case/'build.json')['binaries']['load']
checked=[]
for name,expected in read(case/'manifest.json').items():
    path=(case/name).resolve();assert path.is_relative_to(case.resolve())
    with path.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
    assert actual==expected,name
    checked.append(name)
result=dict(assessment_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),valid_observation=True,
    orchestration_complete=False,original_failure_preserved=True,recovery_observation='unavailable_technical_failure',
    recovery_attempted=False,
    checks=dict(driver_exit_zero=True,full_duration=True,contiguous_sequences=True,raw_manifest_verified=True,cleanup_recovered=True),
    counts=dict(counts),max_completion_elapsed_s=latest,targets=evidence,raw_files_checked=checked,driver_state=state['State'],
    reason='Generator completed the 360s main schedule and exited zero. Docker attach/controller cleanup timed out during severe IO stalls; retained raw manifest matches. No recovery procedure was started, so its outcome is unknown, not a failed SQL warm or healthy recovery.',
    limits='Original failure and cleanup failure remain preserved. Final Pod state absent; supplemental ownership-checked cleanup snapshots/logs exist. Resource gaps and the technically missing recovery validation remain explicit.')
output.write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({k:result[k] for k in ('valid_observation','recovery_observation','counts','max_completion_elapsed_s')}))
