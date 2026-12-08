"""Verify the original Kubernetes reference after attach and cleanup failures."""
import collections, datetime, hashlib, json
from stage12_summarize import BASE
from stage12_analyze import read, rows

case = BASE / 'post-maintenance-kubernetes-default-1800'
output = case / 'salvage-assessment.json'
assert not output.exists()
job = read(case / 'assignment.json')
assert job['duration'] == 1800 and job['study'] == 'post_maintenance_reference' and job['rates'] == [14.5]
assert 'bounded load failed to finish' in read(case / 'failure.json')['error']
recovery = read(case / 'cleanup-recovery.json')
assert recovery['ok']
state_path = BASE / recovery['evidence'] / ('s12-' + BASE.name[-6:] + '-' + case.name + '-main-before.json')
state = read(state_path)
assert state['Config']['Labels']['stage12-owner'] == BASE.name
assert state['State']['ExitCode'] == 0 and not state['State']['Running'] and not state['State']['OOMKilled']
command = state['Config']['Cmd']
assert command[command.index('-duration') + 1] == '1800s'
assert command[command.index('-rps') + 1] == '14.5'
targets = {value['pod_uid']: value['pod'] for value in read(case / 'main-config.json')}
assert len(targets) == job['pods'] == 30
sequences = collections.defaultdict(dict)
counts = collections.Counter()
latest = 0
head = None
for wrapper in rows(case / 'main-wrapped.jsonl'):
    if wrapper['kind'] == 'clock_start':
        assert head is None
        head = wrapper
        continue
    assert wrapper['kind'] == 'request'
    value = json.loads(wrapper['line'])
    uid, sequence = value['pod_uid'], value['sequence']
    assert uid in targets and value['pod'] == targets[uid] and sequence not in sequences[uid]
    sequences[uid][sequence] = value['scheduled_elapsed_seconds']
    latest = max(latest, value['elapsed_seconds'])
    counts['records'] += 1
    counts['dropped'] += int(value.get('error') == 'scheduler_dropped')
    counts['http_errors'] += int(value.get('error') != 'scheduler_dropped' and (bool(value.get('error')) or value['status'] != 200))
assert set(sequences) == set(targets)
interval_ns = int(1e9 / job['rates'][0])
expected_last = int(job['duration'] * 1e9 // interval_ns)
evidence = []
for uid, values in sequences.items():
    last = max(values)
    assert min(values) == 1 and len(values) == last
    assert expected_last - 1 <= last <= expected_last
    for sequence, scheduled in values.items():
        assert abs(scheduled - sequence * interval_ns / 1e9) < 1e-6
    evidence.append(dict(uid=uid, pod=targets[uid], records=last, last_scheduled_s=values[last]))
assert job['duration'] - 1 <= latest <= job['duration'] + 15
assert head['driver_sha256'] == read(case / 'build.json')['binaries']['load']
checked = []
for name, expected in read(case / 'manifest.json').items():
    path = (case / name).resolve()
    assert path.is_relative_to(case.resolve())
    with path.open('rb') as source:
        actual = hashlib.file_digest(source, 'sha256').hexdigest()
    assert actual == expected, 'Original full-file manifest mismatch: ' + name
    checked.append(name)
result = dict(
    assessment_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    valid_observation=True, orchestration_complete=False, original_failure_preserved=True,
    checks=dict(driver_exit_zero=True, full_duration=True, contiguous_sequences=True, raw_manifest_verified=True, cleanup_recovered=True),
    counts=dict(counts), max_completion_elapsed_s=latest, expected_final_sequence=expected_last,
    targets=evidence, raw_files_checked=checked, driver_state=state['State'], driver_state_source=state_path.relative_to(BASE).as_posix(), driver_arguments=command,
    reason='The unchanged generator completed every target sequence through the last scheduling tick (one final tick of cancellation tolerance) and exited zero. Docker attach failed to return within the controller bound; cleanup then encountered Docker timeouts and Kubernetes connection resets. Ownership-checked cleanup subsequently succeeded. Original full-file hashes match.',
    limits='Original failure and cleanup failure remain preserved. A normal final Pod snapshot and normal final log capture were not reached. Supplemental cleanup snapshots/logs exist; sampling gaps and missing normal final state stay explicit. This is the original assigned observation, not a replacement run.',
)
output.write_text(json.dumps(result, indent=2) + '\n')
print(json.dumps({key: result[key] for key in ('valid_observation', 'counts', 'max_completion_elapsed_s')}), flush=True)
