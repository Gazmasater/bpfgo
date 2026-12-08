"""Verify saved measurement integrity, full residuals and structural controls."""
import csv
import hashlib
import json
import math
from pathlib import Path
import sys

def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()

def verify(path):
    raw=list(csv.DictReader((path/'benchmarks-raw.csv').open()))
    summary=list(csv.DictReader((path/'benchmarks-summary.csv').open()))
    assert len(raw)==80 and len(summary)==256
    assert len({(r['pods'],r['mode'],r['repeat']) for r in raw})==80
    checked=0
    for r in raw:
        n=int(r['pods']); mode=r['mode']; rep=r['repeat']
        source=path/f'capture-{n}.json'; prediction=path/f'predictions-{n}-{mode}-{rep}.jsonl'
        assert sha(source)==r['input_sha256'] and sha(prediction)==r['prediction_sha256']
        assert prediction.stat().st_size==int(r['output_bytes'])
        if mode not in ('orbits','service-residual'): continue
        data=json.loads(source.read_text())
        preds=[json.loads(line) for line in prediction.read_text().splitlines()]
        assert len(data['frames'])==len(preds)
        for frame,p in zip(data['frames'],preds):
            if not p['reliable']: continue
            refs=[x for x in p['rows'] if x['scope']=='reference']
            assert len(p['residuals'])==n
            for counts,residual in zip(frame['window']['counts'],p['residuals']):
                success=counts['established']; total=success+counts['errors']; minimum=data['min_samples']
                valid=[success>=minimum,total>=minimum,True]
                values=[1000*counts['duration_sum_seconds']/success if valid[0] else 0,
                        counts['errors']/total if valid[1] else 0, counts['attempts']/frame['window']['seconds']]
                assert valid==residual['valid']
                for k,expected in enumerate(values):
                    if valid[k]:
                        actual=refs[residual['group']]['values'][k]+residual['delta'][k]
                        assert math.isclose(actual,expected,rel_tol=1e-12,abs_tol=1e-12)
                        checked+=1
    for n in (3,10,30,100):
        for rep in range(5):
            assert sha(path/f'predictions-{n}-orbits-{rep}.jsonl')==sha(path/f'predictions-{n}-service-residual-{rep}.jsonl')
    structure=list(csv.DictReader((path/'structure.csv').open()))
    assert len(structure)==320
    for row in structure:
        assert int(row['fp'])==0
        assert int(row['fn'])==(int(row['true_affected']) if row['mode']=='service-residual' else 0)
    manifest=json.loads((path/'manifest.json').read_text())
    root=Path(__file__).resolve().parents[1]
    unchanged=[name for name in manifest['files'] if name.startswith('internal/ebpf/') or name=='bpf_x86_bpfel.go']
    assert unchanged and all(sha(root/name)==manifest['files'][name] for name in unchanged)
    result=dict(ok=True,benchmark_runs=len(raw),summary_rows=len(summary),reconstructed_features=checked,
                structure_cases=len(structure),ebpf_files_unchanged=len(unchanged))
    (path/'verification.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))

if __name__=='__main__': verify(Path(sys.argv[1]))
