"""Export host observations and clock disagreement without assigning an unmeasured cause."""
import csv,datetime,json
from stage12_analyze import rows,csvsave
from stage12_summarize import BASE

def main():
    out=BASE/'analysis';out.mkdir(exist_ok=True)
    host=[];pressure=[];clocks=[];process_io_count=0;process_io_errors=0
    for path in sorted(BASE.glob('windows-host*.jsonl')):
        # PowerShell emits a UTF-8 BOM; every segment retains its independent elapsed origin.
        with path.open(encoding='utf-8-sig') as f:
            for line in f:
                r=json.loads(line);v={k:r.get(k) for k in ('utc','elapsed','free_physical_kb','free_virtual_kb','cpu_percent')};v['segment']=path.name
                for key in ('working_set','private_bytes','handles','threads'):
                    v['docker_'+key]=sum(p.get(key) or 0 for p in r.get('processes',[]) if p['name'].startswith('com.docker'))
                    v['wsl_'+key]=sum(p.get(key) or 0 for p in r.get('processes',[]) if p['name']=='vmmemWSL')
                host.append(v)
    for path in sorted(BASE.glob('windows-pressure*.jsonl')):
        with path.open(encoding='utf-8-sig') as f:
            for line in f:
                r=json.loads(line);v=dict(segment=path.name,utc=r['utc'],elapsed=r.get('elapsed'),error=r.get('error'))
                for group in ('memory','disk'):
                    v.update({group+'_'+k:x for k,x in r.get(group,{}).items()})
                pressure.append(v)
    process_file=BASE/'windows-process-io.jsonl'
    with (out/'windows-process-io.csv').open('w',newline='') as destination:
        writer=None
        if process_file.exists():
            with process_file.open(encoding='utf-8-sig') as f:
                for line in f:
                    r=json.loads(line);process_io_errors+=int('error' in r)
                    for process in r.get('processes',[]):
                        value=dict(utc=r['utc'],elapsed=r['elapsed'],collection_seconds=r['collection_seconds'],
                            collector_cpu_seconds=r.get('collector_cpu_seconds'),**process)
                        if writer is None:writer=csv.DictWriter(destination,fieldnames=list(value));writer.writeheader()
                        writer.writerow(value);process_io_count+=1
    for path in sorted(BASE.glob('wsl-clocks*.jsonl')):
        first=previous=None
        for r in rows(path):
            if first is None:first=r
            v=dict(segment=path.name,utc=datetime.datetime.fromtimestamp(r['utc'],datetime.timezone.utc).isoformat())
            for key in ('monotonic','raw','boottime','utc'):v[key+'_since_start_s']=r[key]-first[key]
            v['utc_minus_monotonic_s']=v['utc_since_start_s']-v['monotonic_since_start_s']
            v['raw_minus_monotonic_s']=v['raw_since_start_s']-v['monotonic_since_start_s']
            v['boottime_minus_monotonic_s']=r['boottime']-r['monotonic']
            if previous:
                for key in ('monotonic','raw','boottime','utc'):v[key+'_step_s']=r[key]-previous[key]
            clocks.append(v);previous=r
    csvsave(out/'windows-host.csv',host);csvsave(out/'windows-pressure.csv',pressure);csvsave(out/'independent-clocks.csv',clocks)
    (out/'host-analysis-method.json').write_text(json.dumps(dict(
        host_samples=len(host),pressure_samples=len(pressure),clock_samples=len(clocks),process_io_rows=process_io_count,process_io_collection_errors=process_io_errors,
        boottime_monotonic_offset_abs_max_s=max((abs(r['boottime_minus_monotonic_s']) for r in clocks),default=None),
        interpretation='Windows PagesInput includes hard faults from mapped files and is not an exclusive swap/pagefile measure. Disk PercentDiskTime can exceed 100 for aggregate/queue counters; it is not clipped. Per-process IO counters include file, network and device IO, not exclusively physical disk traffic; they were added only after the original holds. Collection errors remain in raw files.',
        clocks='Recorded without changing clocksource, NTP, guest/host time, swap or WSL settings. Clock disagreement alone does not establish a hypervisor or NTP bug.',
        scope='Host-wide counters include unrelated processes. Cross-platform comparison does not isolate a unique Windows/WSL causal effect.'),indent=2)+'\n')
    print(json.dumps(dict(host_samples=len(host),pressure_samples=len(pressure),clock_samples=len(clocks))))

if __name__=='__main__':main()
