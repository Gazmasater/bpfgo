"""Small tail inspection of completed raw diagnostics; no live system mutations."""
import json,sys
from pathlib import Path
from stage12_analyze import flat,psi,read
case=Path(sys.argv[1]);path=case/'diagnostics.jsonl';limit=32*1024*1024
with path.open('rb') as f:
    f.seek(0,2);length=f.tell();f.seek(max(0,length-limit));lines=f.read().splitlines()
if length>limit:lines=lines[1:]
with (case/'main-wrapped.jsonl').open() as f:origin=json.loads(next(f))['earliest_start_ns']/1e9
duration=read(case/'assignment.json')['duration'];out=[]
for line in lines:
    try:r=json.loads(line)
    except ValueError:continue
    seconds=r['monotonic']-origin
    if not 0<=seconds<duration:continue
    pg={v['cgroup'] for v in r['processes'] if v['target']=='postgres' or v['target'].endswith('-pg')}
    api={v['cgroup'] for v in r['processes'] if v['cgroup'] not in pg}
    v=dict(seconds=seconds,host_memory_psi=psi(r['host']['pressure/memory']),host_io_psi=psi(r['host']['pressure/io']),
           host_memory_mib={k:round(value/1024,2) for k,value in flat(r['host']['meminfo']).items() if k in ('MemAvailable','Cached','AnonPages')})
    for kind,groups in (('pg',pg),('api',api)):
        c=[r['cgroups'][g] for g in groups]
        v[kind+'_memory_mib']=sum(float(x.get('memory.current','0')) for x in c)/1048576
        v[kind+'_memory_stat_mib']={k:sum(flat(x.get('memory.stat','')).get(k,0) for x in c)/1048576 for k in ('anon','file','shmem','slab')}
        v[kind+'_memory_events']={k:sum(flat(x.get('memory.events','')).get(k,0) for x in c) for k in ('high','max','oom','oom_kill')}
        v[kind+'_memory_psi_max']=max((psi(x.get('memory.pressure','')).get('some_avg10',0) for x in c),default=None)
    out.append(v)
folder=case/'analysis';folder.mkdir(exist_ok=True)
(folder/'tail-pressure-inspection.json').write_text(json.dumps(dict(clock_origin='earliest wrapper start, approximate within normal launch uncertainty',tail_bytes=limit,samples=out),indent=2)+'\n')
selected=sorted(out,key=lambda r:r['host_memory_psi'].get('some_avg10',0),reverse=True)[:3]
print(json.dumps(selected,indent=2))
