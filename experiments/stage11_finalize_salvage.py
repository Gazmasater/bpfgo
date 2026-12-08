"""Seal captured real records after cleanup; never edits measurement contents."""
import json,sys,time
from pathlib import Path
from overload_live import save
from stage10 import digest
base=Path(sys.argv[1]).resolve();path=base/sys.argv[2]
for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json','restoration-verified.json'):
    assert json.loads((base/name).read_text())['ok']
proof=json.loads((path/'completion-exception.json').read_text())
assert proof['metadata_collected_before_cleanup'] and proof['case_not_rerun']
driver=json.loads((path/'driver-pod-state.json').read_text())
assert driver['status']['containerStatuses'][0]['state']['terminated']['exitCode']==0
assert digest(path/'wrapped-requests.jsonl')==proof['node_archive_sha256']
targets={t['pod_uid'] for t in json.loads((path/'targets.json').read_text())}
after={p['metadata']['uid'] for p in json.loads((path/'pods-after.json').read_text())['items'] if not p['metadata'].get('deletionTimestamp')}
assert targets==after
done=json.loads((base/'completed.json').read_text());plan=json.loads((base/'stage11-plan.json').read_text())
assert plan['jobs'][len(done)]['name']==path.name and not (path/'manifest.json').exists()
save(path/'manifest.json',{p.name:digest(p) for p in path.iterdir() if p.is_file()})
save(base/'completed.json',done+[path.name])
save(base/'completion-recovery.json',dict(t=time.monotonic(),case=path.name,case_manifest_sha256=digest(path/'manifest.json'),
    frozen_model_sha256=digest(base/'frozen-model.json'),note='Observed exit 0 and full archive accepted despite later Pod DeadlineExceeded; original status and records retained'))
print(json.dumps(dict(completed=len(done)+1,recovered=path.name)),flush=True)
