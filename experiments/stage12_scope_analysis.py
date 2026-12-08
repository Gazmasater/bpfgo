"""Attribute observed cgroup pressure to its scope, without summing a hierarchy."""
import argparse, csv, datetime, json, re
from pathlib import Path
from stage12_analyze import flat, psi, number, csvsave
from stage12_summarize import BASE

def delta(old, new):
    return new-old if old is not None and new is not None and new>=old else None

def block_io_deltas(before,after):
    def parse(value):
        result={}
        for line in value.splitlines():
            parts=line.split()
            if not parts or not re.fullmatch(r'\d+:\d+',parts[0]):continue
            result[parts[0]]={key:int(value) for field in parts[1:] if '=' in field
                              for key,value in [field.split('=',1)] if value.isdigit()}
        return result
    old=parse(before or '');new=parse(after or '')
    return [dict(device=device,**{key+'_delta':delta(old.get(device,{}).get(key),values.get(key))
            for key in ('rbytes','wbytes','rios','wios','dbytes','dios')}) for device,values in new.items()]

def scope_lines(base):
    paths=sorted(base.glob('cgroup-scope*.jsonl'),key=lambda p:p.stat().st_mtime)
    for path in paths:
        with path.open() as source:
            for line in source:yield path.name,line

def group_row(path, before, after):
    result=dict(path=path,children_count=after.get('children_count'))
    for kind in ('memory','io','cpu'):
        a=psi(before.get(kind+'.pressure','')) if before else {}
        b=psi(after.get(kind+'.pressure',''))
        for scope in ('some','full'):
            result[kind+'_'+scope+'_avg10']=b.get(scope+'_avg10')
            result[kind+'_'+scope+'_stall_us_delta']=delta(a.get(scope+'_total'),b.get(scope+'_total'))
    a=flat(before.get('memory.events.local','')) if before else {}
    b=flat(after.get('memory.events.local',''))
    for name in ('low','high','max','oom','oom_kill'):
        result['memory_local_'+name+'_delta']=delta(a.get(name),b.get(name))
    a=flat(before.get('memory.stat','')) if before else {}
    b=flat(after.get('memory.stat',''))
    for name in ('workingset_refault_file','pgscan_direct','pgsteal_direct','pgmajfault','pswpin','pswpout'):
        result['memory_stat_'+name+'_delta']=delta(a.get(name),b.get(name))
    for name in ('memory.current','memory.max','memory.high','memory.swap.current'):
        result[name.replace('.','_')]=number(after.get(name))
        if name in ('memory.max','memory.high'):
            result[name.replace('.','_')+'_unlimited']=after.get(name,'').strip()=='max'
    a=flat(before.get('cpu.stat','')) if before else {}
    b=flat(after.get('cpu.stat',''))
    for name in ('usage_usec','nr_periods','nr_throttled','throttled_usec'):
        result['cpu_'+name+'_delta']=delta(a.get(name),b.get(name))
    result['cpu_max']=after.get('cpu.max','').strip()
    return result

def names_and_phases():
    meta=json.loads((BASE/'cgroup-scope-metadata.json').read_text())
    names={parts[0]:parts[1]+'/'+parts[2] for line in meta.get('pod_names',{}).get('stdout','').splitlines()
           if len(parts:=line.split())==3 and parts[0]!='UID'}
    def remember(pods):
        for pod in pods:
            m=pod.get('metadata',{});name=m.get('namespace','?')+'/'+m.get('name','?')
            if m.get('uid'):names[m['uid']]=name
            # Static-pod cgroups use the configuration UID, not the mirror Pod UID.
            config_hash=m.get('annotations',{}).get('kubernetes.io/config.hash')
            if config_hash:names[config_hash]=name
    inventory=json.loads((BASE/'inventory.json').read_text())
    remember(json.loads(inventory['pods']['stdout']).get('items',[]))
    phases=[]
    for case in sorted(BASE.iterdir()):
        if not case.is_dir() or not (case/'assignment.json').exists():continue
        job=json.loads((case/'assignment.json').read_text())
        for pattern in ('*pods*.json','*pod-status*.json'):
            for path in case.glob(pattern):
                try:value=json.loads(path.read_text())
                except (ValueError,OSError):continue
                if isinstance(value,dict):remember(value.get('items',[]))
        for phase in ('main','recovery'):
            duration=job.get('duration') if phase=='main' else job.get('recovery',{}).get('duration')
            raw=case/(phase+'-wrapped.jsonl')
            if not duration or not raw.exists():continue
            anchor=case/('analysis' if phase=='main' else 'analysis-recovery')/'clock-anchor.json'
            if anchor.exists():
                value=json.loads(anchor.read_text());origin=value['origin'];uncertainty=value['uncertainty']
            else:
                with raw.open() as f:
                    try:value=json.loads(next(f))
                    except (ValueError,StopIteration):continue
                if value.get('kind')!='clock_start':continue
                origin=value['earliest_start_ns']/1e9;uncertainty=None
            phases.append(dict(case=case.name,phase=phase,start=origin,end=origin+duration,
                               anchor_uncertainty_s=uncertainty))
    return names,phases,meta

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true');args=parser.parse_args()
    if not args.live:assert (BASE/'stop-windows-monitor').exists(),'Final analysis requires stopped collection'
    folder=BASE/('analysis-scope-live' if args.live else 'analysis');folder.mkdir(exist_ok=True)
    names,phases,meta=names_and_phases();aggregates={};events=[];io_events=[];previous=None;segment=None;frames=0;bad=0;start=end=None
    output=(folder/'cgroup-scope.csv').open('w',newline='');writer=None
    block_output=(folder/'cgroup-block-io.csv').open('w',newline='');block_writer=None;block_rows=0
    if True:
        for current_segment,line in scope_lines(BASE):
            if current_segment!=segment:previous=None;segment=current_segment
            try:frame=json.loads(line)
            except ValueError:
                if args.live:bad+=1;continue
                raise
            frames+=1;start=start or frame['utc'];end=frame['utc']
            dt=frame['monotonic_start']-previous['monotonic_start'] if previous else None
            matched=[p for p in phases if p['start']<=frame['monotonic_start']<p['end']]
            assert len(matched)<=1,'Measurements unexpectedly overlap'
            phase=matched[0] if matched else {}
            current=[]
            for path,after in frame['cgroups'].items():
                before=previous['cgroups'].get(path) if previous else None
                row=group_row(path,before,after)
                match=re.search(r'pod([0-9a-f_]{32,36})(?=\.slice)',path)
                row.update(segment=segment,utc=frame['utc'],monotonic=frame['monotonic_start'],interval_s=dt,
                           case=phase.get('case'),phase=phase.get('phase'),
                           seconds=frame['monotonic_start']-phase['start'] if phase else None,
                           anchor_uncertainty_s=phase.get('anchor_uncertainty_s'),
                           pod=names.get(match[1].replace('_','-')) if match else None,
                           collection_seconds=frame['collection_seconds'])
                current.append(row)
                for device in block_io_deltas(before.get('io.stat','') if before else '',after.get('io.stat','')):
                    block={key:row[key] for key in ('segment','utc','monotonic','interval_s','case','phase','seconds','path','pod','collection_seconds')}
                    block.update(device)
                    if block_writer is None:block_writer=csv.DictWriter(block_output,fieldnames=list(block));block_writer.writeheader()
                    block_writer.writerow(block);block_rows+=1
            active=[r['path'] for r in current if (r['memory_some_stall_us_delta'] or 0)>0]
            io_active=[r['path'] for r in current if (r['io_some_stall_us_delta'] or 0)>0]
            for row in current:
                row['deepest_memory_pressure_scope']=row['path'] in active and not any(
                    other!=row['path'] and other.startswith(row['path'].rstrip('/')+'/') for other in active)
                row['deepest_io_pressure_scope']=row['path'] in io_active and not any(
                    other!=row['path'] and other.startswith(row['path'].rstrip('/')+'/') for other in io_active)
                if writer is None:writer=csv.DictWriter(output,fieldnames=list(row));writer.writeheader()
                writer.writerow(row)
                total=aggregates.setdefault(row['path'],dict(path=row['path'],pod=row['pod'],samples=0,
                    memory_pressure_intervals=0,deepest_pressure_intervals=0,first_utc=frame['utc']))
                total['samples']+=1;total['last_utc']=frame['utc'];total['pod']=row['pod'] or total['pod']
                total['memory_pressure_intervals']+=int((row['memory_some_stall_us_delta'] or 0)>0)
                total['deepest_pressure_intervals']+=int(row['deepest_memory_pressure_scope'])
                for key,value in row.items():
                    if key.endswith('_delta'):
                        total.setdefault(key+'_known_intervals',0)
                        if value is not None:
                            total[key+'_known_intervals']+=1;total[key+'_sum']=total.get(key+'_sum',0)+value
                    elif key.endswith('_avg10') or key in ('memory_current','memory_swap_current'):
                        if value is not None:total[key+'_max']=max(total.get(key+'_max',value),value)
                if row['deepest_memory_pressure_scope'] or any((row.get('memory_local_'+key+'_delta') or 0)>0 for key in ('max','high','oom','oom_kill')):
                    events.append(row)
                if row['deepest_io_pressure_scope']:io_events.append(row)
            previous=frame
    output.close();block_output.close();csvsave(folder/'cgroup-scope-summary.csv',list(aggregates.values()));csvsave(folder/'cgroup-pressure-events.csv',events)
    csvsave(folder/'cgroup-io-pressure-events.csv',io_events)
    report=dict(live=args.live,frames=frames,incomplete_lines_skipped=bad,first_utc=start,last_utc=end,
                unique_cgroups=len(aggregates),event_rows=len(events),io_event_rows=len(io_events),block_io_rows=block_rows,collection_metadata=meta,
                segments=[p.name for p in sorted(BASE.glob('cgroup-scope*.jsonl'),key=lambda p:p.stat().st_mtime)],
                method='Pressure and memory.events.local are kept per cgroup. Parent/child values must not be added. Deepest observed memory-pressure scope is an attribution of measured stalls, not proof of causal effects on HTTP. Unknown, reset and first counters have no delta. Historical cumulative counters are not treated as new events. Dynamic cgroups can disappear between samples.',
                alignment='CLOCK_MONOTONIC, same WSL kernel. No counter delta across a segment boundary. Live cases without a completed clock anchor use the earliest-start bound and have unknown uncertainty; final cases use the measured anchor. A sample is assigned by collection start; collection is not atomic. Counter intervals may straddle phase boundaries.',
                additional_counters='memory.stat and per-device io.stat are available only in the continuation segment and saved one-shot snapshots, not the original continuous segment. Missing, first and reset counters stay unknown. Block IO rows remain separate by guest device and cgroup; do not sum a cgroup hierarchy or stacked devices, or equate guest bytes to uncached Windows physical IO.')
    (folder/'cgroup-scope-method.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:report[k] for k in ('live','frames','first_utc','last_utc','unique_cgroups','event_rows')}))

if __name__=='__main__':main()
