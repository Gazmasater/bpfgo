"""Preserve a truncated held-out attempt without replacing it by a retry."""
import json,math,shutil
from stage10 import digest
from overload_live import save

def preserve(source,target,job):
    assert job['split']=='test'
    assert json.loads((source/'assignment.json').read_text())==job
    original={p.name:digest(p) for p in source.iterdir() if p.is_file()}
    shutil.copytree(source,target)
    partial=target/'wrapped-requests.partial.jsonl';count=0;bad=0;latest=0.
    with partial.open('rb') as stream,(target/'requests.jsonl').open('w') as out:
        invalid_seen=False
        for line in stream:
            try:e=json.loads(line)
            except ValueError:
                bad+=1;invalid_seen=True;continue
            assert not invalid_seen,'invalid archive record before final tail'
            if e.get('kind')=='request':
                r=json.loads(e['line']);latest=max(latest,r['elapsed_seconds']);count+=1
                out.write(e['line']+'\n')
    assert count>0 and bad<=1
    record=dict(reason='node /run full; driver archive truncated; held-out attempt retained without rerun',
        source=str(source),original_sha256=original,complete_request_records=count,invalid_tail_records=bad,
        latest_complete_record_elapsed=latest,truth_known_through_seconds=max(0,math.floor(latest)-1),
        final_pod_states_observed=False,attempt_complete=False,
        note='Last partial second plus one second of ordering uncertainty and all later truth are unknown; original bytes unchanged')
    save(target/'incomplete-case.json',record)
    save(target/'manifest.json',{p.name:digest(p) for p in target.iterdir() if p.is_file()})
    return record
