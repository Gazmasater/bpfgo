#!/usr/bin/env python3
"""Paired, randomized, isolated-process benchmark of real recorded windows.

CSV files are machine-readable experiment measurements, not workbook exports.
No live capture is synthesized or expanded. Source labels never enter Step.
"""
import csv
import datetime as dt
import hashlib
import json
import platform
import random
import statistics as stats
import shutil
import subprocess
import sys
from pathlib import Path
from compare import ROOT, from_stage4, score, save

MODES = ['individual', 'service', 'service-residual', 'orbits']
FIELDS = ['core_cpu_ns_per_window', 'core_wall_ns_per_window',
          'allocated_bytes_per_window', 'allocations_per_window',
          'retained_heap_bytes_per_analyzer', 'model_payload_bytes', 'state_payload_bytes',
          'output_bytes', 'json_bytes_per_window', 'export_cpu_ns_per_window',
          'export_wall_ns_per_window', 'export_allocated_bytes_per_window',
          'export_allocations_per_window', 'setup_cpu_seconds', 'setup_wall_seconds', 'rss_bytes']

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def csv_write(path, rows):
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)

def main():
    out = ROOT/'experiments/results'/dt.datetime.now(dt.timezone.utc).strftime('stage6-%Y%m%d-%H%M%S')
    out.mkdir(parents=True)
    plan = dict(modes=MODES, scales=[3,10,30,100], repeats=5, seed=20261205,
                seconds=.6, detector='shared EWMA + peer MAD; 2 contiguous reliable windows',
                export='all valid individual residuals, floating-point reconstruction',
                provenance='replay of real stage4/5 captures; not independent live repeats')
    save(out/'plan.json', plan)
    sources = [ROOT/'results/faults-20261205-001730/windows.jsonl']
    sources += [ROOT/f'experiments/results/live-20261205-004703/live-{n}.json' for n in (10,30,100)]
    code = list(ROOT.glob('*.go'))
    for package in ('cmd','internal','pkg'): code += list((ROOT/package).rglob('*.go'))
    code += list((ROOT/'internal/ebpf').rglob('*.[ch]'))
    code += list((ROOT/'experiments').glob('*.py')) + [ROOT/'go.mod', ROOT/'go.sum']
    for source in code:
        target=out/'source'/source.relative_to(ROOT); target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,target)
    save(out/'manifest.json', dict(utc=dt.datetime.now(dt.timezone.utc).isoformat(),
         platform=platform.platform(), cpu=Path('/proc/cpuinfo').read_text().split('model name')[1].split('\n')[0],
         binary_sha256=sha(ROOT/'bin/analyzer'), files={str(p.relative_to(ROOT)):sha(p) for p in sources+code},
         git_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()))
    datasets = {}
    for n in plan['scales']:
        data = from_stage4(sources[0].parent) if n==3 else json.loads((ROOT/f'experiments/results/live-20261205-004703/live-{n}.json').read_text())
        path=out/f'capture-{n}.json'; save(path,data); datasets[n]=(data,path)
    raw=[]; quality=[]; outputs={}; rng=random.Random(plan['seed'])
    jobs=[(n,m) for n in plan['scales'] for m in MODES]
    for rep in range(plan['repeats']):
        rng.shuffle(jobs)
        for n, mode in jobs:
            data,path=datasets[n]; pred=out/f'predictions-{n}-{mode}-{rep}.jsonl'
            result=subprocess.run([str(ROOT/'bin/analyzer'),'-input',str(path),'-mode',mode,
                   '-output',str(pred),'-benchmark',f"{plan['seconds']}s"],capture_output=True,text=True,check=True,timeout=120)
            item=json.loads(result.stdout)
            item['json_bytes_per_window']=item['output_bytes']/item['frames']
            row=dict(pods=n,mode=mode,repeat=rep,input_sha256=sha(path),prediction_sha256=sha(pred),
                     **{k:item[k] for k in FIELDS})
            raw.append(row)
            with (out/'raw.jsonl').open('a') as f: f.write(json.dumps(dict(item,repeat=rep,input_sha256=sha(path)))+'\n')
            if (n,mode) in outputs and outputs[n,mode] != sha(pred): raise AssertionError('nondeterministic predictions')
            outputs[n,mode]=sha(pred)
            q=score(data,[json.loads(line) for line in pred.read_text().splitlines()],mode)
            quality.append(dict(pods=n,mode=mode,repeat=rep,**q))
            print(json.dumps(dict(pods=n,mode=mode,repeat=rep,cpu_ns=item['core_cpu_ns_per_window'])),flush=True)
    summaries=[]
    for n in plan['scales']:
        if outputs[n,'service-residual'] != outputs[n,'orbits']: raise AssertionError('equal partitions differ')
        for mode in MODES:
            items=[r for r in raw if r['pods']==n and r['mode']==mode]
            for field in FIELDS:
                values=[r[field] for r in items]; quartiles=stats.quantiles(values,n=4,method='inclusive')
                summaries.append(dict(pods=n,mode=mode,metric=field,n=len(values),median=stats.median(values),
                                      min=min(values),max=max(values),q25=quartiles[0],q75=quartiles[2]))
    csv_write(out/'benchmarks-raw.csv',raw); csv_write(out/'benchmarks-summary.csv',summaries)
    save(out/'quality.json',quality)
    save(out/'equivalence.json',dict(all_equal=True,scales=plan['scales'],repeats=5,
                                   comparison='byte-identical predictions: service-residual versus orbits'))
    (out/'structure.csv').write_bytes(subprocess.check_output([str(ROOT/'bin/relations')]))
    subprocess.run([sys.executable,str(ROOT/'experiments/verify_stage6.py'),str(out)],check=True)
    print('RESULT '+str(out),flush=True)

if __name__=='__main__': main()
