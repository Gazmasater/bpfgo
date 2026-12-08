#!/usr/bin/env python3
"""Identical-input comparison; replay and live provenance are kept distinct."""
import copy
import datetime as dt
import gzip
import hashlib
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PLAN = json.loads((ROOT/'experiments/plan.json').read_text())
if (PLAN['confirm_windows'], PLAN['latency_limit_ms'], PLAN['error_limit']) != (2,20,0.1):
    raise ValueError('this analyzer build implements fixed confirmation=2, latency=20ms, error=0.1; change Go rules and tests before changing the declared plan')


def save(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n')


def graph(pods):
    n = len(pods)
    generators = []
    for i in range(n-1):
        p = list(range(n)); p[i], p[i+1] = p[i+1], p[i]; generators.append(p)
    return dict(pods=pods, edges=[dict(pod=i, service=p['service'], direction='outbound') for i,p in enumerate(pods)], generators=generators)


def from_stage4(directory):
    rows = [json.loads(x) for x in (directory/'windows.jsonl').read_text().splitlines()]
    trials = {x['name']: x for x in json.loads((directory/'trials.json').read_text())}
    orbits = [next(o for g in r['report']['groups'] for o in g['dependency_orbits']
                   if o['service']['name']=='postgres' and o['direction']=='outbound') for r in rows]
    pods = [dict(uid=p['pod_uid'], name=p['pod'], color=p['namespace']+'/'+p['node_uid']+'/'+p['replica_signature'],
                 service=orbits[0]['service']['uid']) for p in orbits[0]['members']]
    positions = {p['uid']: i for i,p in enumerate(pods)}
    frames=[]
    for index,(row,orbit) in enumerate(zip(rows,orbits),1):
        if [p['pod_uid'] for p in orbit['members']] != [p['uid'] for p in pods]:
            raise ValueError('topology changed in source capture')
        counts=[{k:p[k] for k in ('attempts','established','errors','duration_sum_seconds')} for p in orbit['members']]
        frames.append(dict(window=dict(sequence=index, seconds=row['report']['elapsed_seconds'], reliable=row['report']['reliable'], counts=counts),
                           phase=row['phase'],trial=row['trial'],scored=row['scored'], affected=[positions[x] for x in row['affected']],
                           common=row['common_expected'],elapsed=row['elapsed'],fault_start=trials.get(row['trial'],{}).get('start',0)))
    return dict(source='live-stage4-capture',graph=graph(pods),min_samples=20,frames=frames)


def expand(original,n):
    if n==3:return copy.deepcopy(original)
    d=copy.deepcopy(original);d['source']='synthetic-expansion-of-live-stage4'
    first=d['graph']['pods'][0]
    d['graph']=graph([dict(first,uid=f'replay-pod-{i:03d}',name=f'replay-pod-{i:03d}') for i in range(n)])
    local_targets={f['trial']:f['affected'][0] for f in original['frames'] if f['phase']=='fault' and len(f['affected'])==1}
    for frame in d['frames']:
        old=frame['window']['counts'];affected=frame['affected']
        if frame['common']:
            frame['window']['counts']=[copy.deepcopy(old[i%3]) for i in range(n)];frame['affected']=list(range(n))
        elif frame['trial'] in local_targets:
            target=local_targets[frame['trial']]
            healthy=next(i for i in range(3) if i != target)
            frame['window']['counts']=[copy.deepcopy(old[healthy]) for i in range(n)]
            frame['window']['counts'][target]=copy.deepcopy(old[target])
        else:
            frame['window']['counts']=[copy.deepcopy(old[i%3]) for i in range(n)]
    return d


def matrix(pairs):
    result=dict(tp=0,fp=0,fn=0,tn=0)
    for truth,predicted in pairs:result[('tp' if predicted else 'fn') if truth else ('fp' if predicted else 'tn')]+=1
    def ratio(a,b):return a/b if b else None
    result.update(precision=ratio(result['tp'],result['tp']+result['fp']),recall=ratio(result['tp'],result['tp']+result['fn']),
                  accuracy=ratio(result['tp']+result['tn'],len(pairs)),false_positive_rate=ratio(result['fp'],result['fp']+result['tn']))
    return result


def score(dataset,predictions,mode):
    frames=dataset['frames'];n=len(dataset['graph']['pods'])
    if len(predictions)!=len(frames):raise ValueError('missing predictions')
    selected=[(f,p) for f,p in zip(frames,predictions) if f['scored']]
    service=matrix([(bool(f['affected']),p['service_alert']) for f,p in selected])
    local=None
    if mode!='service':local=matrix([(i in f['affected'],i in (p['affected'] or [])) for f,p in selected for i in range(n)])
    common=None if mode=='service' else matrix([(f['common'],p['common_alert']) for f,p in selected])
    all_windows=matrix([(bool(f['affected']),p['service_alert']) for f,p in zip(frames,predictions)])
    trials={}
    for f,p in zip(frames,predictions):
        if f['phase']!='fault':continue
        t=trials.setdefault(f['trial'],dict(detected=False,first_alert_seconds=None,first_correct_seconds=None,localized=None if mode=='service' else False))
        if p['service_alert']:
            t['detected']=True
            if t['first_alert_seconds'] is None:t['first_alert_seconds']=f['elapsed']-f['fault_start']
        if mode!='service' and set(p['affected'] or [])==set(f['affected']) and p['common_alert']==f['common']:
            t['localized']=True
            if t['first_correct_seconds'] is None:t['first_correct_seconds']=f['elapsed']-f['fault_start']
    latency_key='first_alert_seconds' if mode=='service' else 'first_correct_seconds'
    latency=[t[latency_key] for t in trials.values() if t[latency_key] is not None]
    return dict(service_windows=service,pod_windows=local,common_windows=common,all_service_windows=all_windows,trials=trials,
                missed_trials=sum(not t['detected'] for t in trials.values()),
                missed_localizations=None if mode=='service' else sum(not t['localized'] for t in trials.values()),
                latency_median_seconds=statistics.median(latency) if latency else None,
                covered_scored_windows=sum(p['reliable'] and not p['missing'] for _,p in selected),scored_windows=len(selected))


def run_dataset(path,output,repeats=None):
    dataset=json.loads(path.read_text());n=len(dataset['graph']['pods']);label=path.stem
    raw=[];quality={};rng=random.Random(PLAN['order_seed']+n)
    for rep in range(PLAN['repeats'] if repeats is None else repeats):
        modes=PLAN['modes'][:];rng.shuffle(modes)
        for mode in modes:
            pred=output/f'{label}-{mode}.jsonl'
            cmd=[str(ROOT/'bin/analyzer'),'-input',str(path),'-mode',mode,'-benchmark',str(PLAN['benchmark_seconds'])+'s']
            if rep==0:cmd+=['-output',str(pred)]
            p=subprocess.run(cmd,capture_output=True,text=True,check=True,timeout=90)
            item=json.loads(p.stdout);item.update(repeat=rep,dataset=label);raw.append(item)
            with (output/'benchmarks.jsonl').open('a') as f:f.write(json.dumps(item)+'\n')
            if rep==0:
                quality[mode]=score(dataset,[json.loads(x) for x in pred.read_text().splitlines()],mode)
                quality[mode]['output_gzip_bytes']=len(gzip.compress(pred.read_bytes(),mtime=0))
            print(json.dumps(dict(event='benchmark',dataset=label,mode=mode,repeat=rep,cpu_ns=item['core_cpu_ns_per_window'],heap=item['retained_heap_bytes_per_analyzer'])),flush=True)
    summaries={}
    fields=['core_cpu_ns_per_window','core_wall_ns_per_window','export_cpu_ns_per_window','rss_bytes',
            'retained_heap_bytes_per_analyzer','model_payload_bytes','state_payload_bytes',
            'output_bytes','allocated_bytes_per_window','allocations_per_window','setup_cpu_seconds']
    for mode in PLAN['modes']:
        items=[r for r in raw if r['mode']==mode]
        summaries[mode]={field:dict(median=statistics.median(r[field] for r in items),min=min(r[field] for r in items),max=max(r[field] for r in items)) for field in fields}
        summaries[mode]['quality']=quality[mode]
    i,o=summaries['individual'],summaries['orbits']
    cpu_reduction=1-o['core_cpu_ns_per_window']['median']/i['core_cpu_ns_per_window']['median']
    memory_reduction=1-o['model_payload_bytes']['median']/i['model_payload_bytes']['median']
    extra=o['quality']['missed_localizations']-i['quality']['missed_localizations']
    # Paired event latency; missing either mode is a failure, never an omitted pair.
    ratios=[]
    for name,it in i['quality']['trials'].items():
        ot=o['quality']['trials'][name]
        if it['first_correct_seconds'] is None or ot['first_correct_seconds'] is None:ratios.append(None)
        else:ratios.append(ot['first_correct_seconds']/it['first_correct_seconds']-1)
    delay=max(ratios) if ratios and all(x is not None for x in ratios) else None
    result=dict(source=dataset['source'],pods=n,input_file_bytes=path.stat().st_size,input_gzip_bytes=len(gzip.compress(path.read_bytes(),mtime=0)),
                input_window_bytes=sum(len(json.dumps(f['window'],separators=(',',':')).encode())+1 for f in dataset['frames']),
                topology_json_bytes=len(json.dumps(dataset['graph'],separators=(',',':')).encode()),
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),modes=summaries,
                criteria=dict(cpu_reduction=cpu_reduction,model_memory_reduction=memory_reduction,extra_missed_trials=extra,max_paired_latency_increase=delay,
                passed=cpu_reduction>=.3 and memory_reduction>=.3 and extra<=0 and delay is not None and delay<=.1))
    save(output/(label+'-comparison.json'),result)
    return result


if __name__=='__main__':
    directory=ROOT/'experiments/results'/dt.datetime.now(dt.timezone.utc).strftime('compare-%Y%m%d-%H%M%S')
    directory.mkdir(parents=True);save(directory/'plan.json',PLAN)
    source=ROOT/'results/faults-20261205-001730'
    original=from_stage4(source)
    print(directory,flush=True)
    for n in PLAN['scales']:
        path=directory/f'replay-{n}.json';save(path,expand(original,n));run_dataset(path,directory)
