"""Preserve expiring control-plane events after the current load is cleaned up."""
import datetime
import json
import subprocess
import sys
import time

from stage12_remaining import ROOT, BASE
from stage12_status import cleanup_complete

case = BASE / 'post-maintenance-kubernetes-default-1800'
next_case = BASE / 'renewal-kubernetes-cpu1-1800'
record = BASE / 'controlplane-boundary-observation.json'
assert not record.exists()
deadline = time.monotonic() + 3600
while not cleanup_complete(case):
    if time.monotonic() > deadline:
        raise RuntimeError('No verified cleanup boundary within one hour')
    time.sleep(2)

started = datetime.datetime.now(datetime.timezone.utc).isoformat()
# Avoid introducing this extra log collection into a later scheduled load.
def next_main_exists():
    return any((next_case / name).exists() for name in ('main-wrapped.jsonl', 'main-requests.jsonl'))

assert not next_main_exists(), 'Next main load already started'
result = subprocess.run(
    [sys.executable, '-u', 'experiments/stage12_controlplane_snapshot.py'],
    cwd=ROOT, capture_output=True, text=True, timeout=90,
)
record.write_text(json.dumps(dict(
    started_utc=started,
    finished_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    purpose='Preserve previous logs/events for the second observed etcd restart, after owned workload cleanup and before the next scheduled load.',
    previous_case=case.name,
    next_case=next_case.name,
    next_main_exists_at_finish=next_main_exists(),
    returncode=result.returncode, stdout=result.stdout, stderr=result.stderr,
), indent=2) + '\n')
print(result.stdout, flush=True)
if result.returncode:
    raise RuntimeError(result.stderr)
