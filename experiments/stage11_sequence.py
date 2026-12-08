"""Run the actuator transport check, then the already frozen main plan."""
import json,subprocess,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
before=set((root/'experiments/results').glob('live-*'))
subprocess.run([sys.executable,'-u','experiments/stage11.py','--plan','experiments/stage11-actuator-plan.json'],cwd=root,check=True)
created=set((root/'experiments/results').glob('live-*'))-before
assert len(created)==1
base=created.pop()
for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json'):
    assert json.loads((base/name).read_text())['ok']
events=[json.loads(line) for line in (base/'pilot-000/interventions.jsonl').read_text().splitlines()]
changed=next(e for e in events if e['action'].get('tcp_ms')==20)
assert len(changed['ack'])==30 and changed['completed']-changed['started']<2,'TCP step transport too slow'
print('ACTUATOR_CHECK_OK',base,changed['completed']-changed['started'],flush=True)
subprocess.run([sys.executable,'-u','experiments/stage11.py','--plan','experiments/stage11-main-plan.json'],cwd=root,check=True)
