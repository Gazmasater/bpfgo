"""Read-only progress summary, without opening test assignments or diagnoses."""
import argparse
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def status(base):
    plan=read(base/'stage10-plan.json'); completed=read(base/'completed.json')
    calibration=plan['calibration_repeats']*len(plan['scenarios'])
    total_test=plan['test_repeats']*len(plan['scenarios'])
    result=dict(calibration_completed=min(len(completed),calibration),
        test_completed=max(0,len(completed)-calibration),test_total=total_test,
        model_frozen=(base/'frozen-model.json').exists())
    cases=sorted(base.glob('run-*'))
    if cases:
        current=cases[-1]; latest=dict(run=current.name,committed=current.name in completed)
        frames=current/'measurements.jsonl'
        if frames.exists():
            data=[]; lines=frames.read_text().splitlines(); partial=False
            for i,line in enumerate(lines):
                try: data.append(json.loads(line))
                except json.JSONDecodeError:
                    if i!=len(lines)-1: raise
                    partial=True
            latest.update(windows=len(data),reliable=sum(f['reliable'] for f in data),partial_last_line=partial)
        result['latest']=latest
    result['cleanup']={name:read(base/name)['ok'] if (base/name).exists() else None
        for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json')}
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('directory',type=Path)
    print(json.dumps(status(parser.parse_args().directory.resolve())))
