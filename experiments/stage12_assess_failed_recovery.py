"""Verify history-2 main observations, retaining the failed reset as a negative result."""
import collections,datetime,hashlib,json
from stage12_summarize import BASE
from stage12_analyze import read,rows

case=BASE/'history-2';output=case/'recovery-failure-assessment.json'
assert not output.exists()
job=read(case/'assignment.json');failure=read(case/'failure.json')
assert job['study']=='hysteresis_recovery' and job['duration']==360
assert '503' in failure['error'] and 'sql_warm' in failure['traceback']
assert read(case/'cleanup.json')['ok'] and read(case/'main-complete.json')['ok']
assert not (case/'recovery-complete.json').exists() and not (case/'recovery-wrapped.jsonl').exists()
state=read(case/'driver-state.json')[0]
assert state['Config']['Labels']['stage12-owner']==BASE.name
assert state['State']['ExitCode']==0 and not state['State']['Running'] and not state['State']['OOMKilled']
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
assert job['duration']<=latest<=job['duration']+5
assert head['driver_sha256']==read(case/'build.json')['binaries']['load']
checked=[]
for name,expected in read(case/'manifest.json').items():
    path=(case/name).resolve();assert path.is_relative_to(case.resolve())
    with path.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
    assert actual==expected,name
    checked.append(name)
result=dict(assessment_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    valid_main_observation=True,recovery_observed_failed=True,phase='sql_warm',validation_started=False,
    protocol_failed=True,error=failure['error'],original_failure_preserved=True,
    checks=dict(driver_exit_zero=True,full_duration=True,contiguous_sequences=True,raw_manifest_verified=True,cleanup_complete=True),
    counts=dict(counts),max_completion_elapsed_s=latest,targets=evidence,raw_files_checked=checked,
    reason='The full 360s main load exited zero with contiguous per-target observations. After the declared 30s pause, SQL warm returned HTTP503 before recovery validation. This is a negative recovery-procedure outcome, not a successful reset or a replacement run.',
    limits='Original failure.json, cleanup.json and manifest remain unchanged. No after-recovery state or validation HTTP exists. Last pre-recovery/periodic Pod state gives only partial restart evidence. The absence of validation measurements is not zero latency or zero errors.')
output.write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({k:result[k] for k in ('valid_main_observation','recovery_observed_failed','counts','max_completion_elapsed_s')}))
