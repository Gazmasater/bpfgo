"""Assess complete HTTP observations without erasing a failed orchestration result."""
import collections,datetime,hashlib,json,math
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
CASE=BASE/'hold-kubernetes-1800'
assert not (CASE/'salvage-assessment.json').exists()
job=json.loads((CASE/'assignment.json').read_text());assert job['duration']==1800 and job['rates']==[14.5] and job['pods']==30
assert json.loads((CASE/'cleanup-recovery.json').read_text())['ok']
state=json.loads((CASE/'s12-222306-hold-kubernetes-1800-main-final.json').read_text())[0]
assert state['State']['ExitCode']==0 and not state['State']['Running'] and not state['State']['OOMKilled']
assert state['Config']['Labels']['stage12-owner']==BASE.name
targets={v['pod_uid']:v['pod'] for v in json.loads((CASE/'main-config.json').read_text())}
assert len(targets)==30
sequences=collections.defaultdict(set);scheduled=collections.defaultdict(list);counts=collections.Counter();last=0;head=None
interval_ns=int(1e9/14.5);max_expected=int(1800*1e9//interval_ns)
with (CASE/'main-wrapped.jsonl').open() as source:
    for line in source:
        wrapper=json.loads(line)
        if wrapper.get('kind')=='clock_start':assert head is None;head=wrapper;continue
        assert wrapper['kind']=='request'
        value=json.loads(wrapper['line']);uid=value['pod_uid'];sequence=value['sequence']
        assert uid in targets and value['pod']==targets[uid]
        assert sequence not in sequences[uid],(uid,sequence)
        assert abs(value['scheduled_elapsed_seconds']-sequence*interval_ns/1e9)<1e-6
        sequences[uid].add(sequence);scheduled[uid].append(value['scheduled_elapsed_seconds'])
        counts['records']+=1;counts['dropped']+=int(value.get('error')=='scheduler_dropped')
        counts['http_errors']+=int(value.get('error')!='scheduler_dropped' and (bool(value.get('error')) or value['status']!=200))
        last=max(last,value['elapsed_seconds'])
assert set(sequences)==set(targets)
evidence=[]
for uid,values in sequences.items():
    end=max(values)
    assert min(values)==1 and len(values)==end,'Sequence gap in '+uid
    assert max_expected-1<=end<=max_expected,'Incomplete scheduled duration in '+uid
    evidence.append(dict(uid=uid,pod=targets[uid],records=len(values),last_sequence=end,last_scheduled_s=max(scheduled[uid])))
assert 1800<=last<=1805,last
assert head['driver_sha256']==json.loads((CASE/'build.json').read_text())['binaries']['load']
manifest=json.loads((CASE/'manifest.json').read_text());checked=[]
for name,expected in manifest.items():
    path=(CASE/name).resolve();assert path.is_relative_to(CASE.resolve())
    with path.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
    assert actual==expected,'Raw manifest mismatch: '+name
    checked.append(name)
result=dict(valid_observation=True,orchestration_complete=False,original_failure_preserved=True,
    assessment_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    reason='Generator container exited 0 after the full scheduled interval. All per-target sequence numbers are contiguous through the last scheduling tick (one final tick of cancellation tolerance). The attached Docker CLI did not terminate within the controller bound; cleanup initially failed during severe host/control-plane pressure. Original failure.json and cleanup.json remain unchanged.',
    checks=dict(driver_exit_zero=True,full_duration=True,contiguous_sequences=True,raw_manifest_verified=True,cleanup_recovered=True),
    counts=dict(counts),max_completion_elapsed_s=last,expected_final_sequence=max_expected,targets=evidence,
    driver_state=state['State'],raw_files_checked=checked,
    limits='HTTP load observations are usable including the severe failure interval. Exact final Pod state and PostgreSQL current/previous logs were not captured by normal finalization. Resource sampling gaps remain gaps; recovery of the measurement does not turn the system behavior into a successful healthy run.')
(CASE/'salvage-assessment.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({k:result[k] for k in ('valid_observation','orchestration_complete','counts','max_completion_elapsed_s','expected_final_sequence')}))
