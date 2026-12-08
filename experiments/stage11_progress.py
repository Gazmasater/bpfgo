"""Read-only progress without evaluating held-out measurements."""
import json
from pathlib import Path

root=Path(__file__).resolve().parents[1]
bases=sorted(p for p in (root/'experiments/results').glob('live-*') if (p/'stage11-plan.json').exists())
base=bases[-1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
done=read(base/'completed.json')
plan=read(base/'stage11-plan.json')
cases=sorted(p for p in base.iterdir() if p.is_dir() and (p/'assignment.json').exists())
result=dict(base=base.name,completed=len(done))
if cases:
    case=cases[-1];a=read(case/'assignment.json')
    result.update(run=case.name,scenario=a['scenario'],split=a['split'],duration=a['duration_seconds'],phase='setup')
    path=case/'measurements.jsonl'
    if path.exists() and path.stat().st_size:
        try:
            with path.open('rb') as f:
                f.seek(max(0,path.stat().st_size-65536));last=json.loads(f.read().splitlines()[-1])
            anchor=read(case/'clock-anchor-baseline.json')
            result.update(seconds=round(last['t']-anchor['origin'],1),phase='measurement')
        except (ValueError,KeyError,FileNotFoundError):pass
    if case.name in done:result['phase']='between runs / cleanup'
result['model_frozen']=(base/'model-freeze.json').exists()
if cases and not (base/'source/experiments/stage11.py').exists():
    result['phase']='checkpoint transfer';result['copied_directories']=len(cases)
print(json.dumps(result))
