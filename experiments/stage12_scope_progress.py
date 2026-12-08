"""Recent cgroup pressure increments; parent and child rows are not additive."""
import json,re,sys
from stage12_analyze import flat,psi
from stage12_summarize import BASE
path=max(BASE.glob('cgroup-scope*.jsonl'),key=lambda p:p.stat().st_mtime);limit=2*1024*1024
with path.open('rb') as f:
    f.seek(0,2);length=f.tell();f.seek(max(0,length-limit));lines=f.read().splitlines()
if length>limit:lines=lines[1:]
values=[]
for line in lines:
    try:values.append(json.loads(line))
    except ValueError:pass
if len(values)<2:print('Not enough complete scope samples');raise SystemExit()
a,b=(values[0],values[-1]) if '--recent-window' in sys.argv else values[-2:]
meta=json.loads((BASE/'cgroup-scope-metadata.json').read_text())
names={parts[0]:parts[1]+'/'+parts[2] for line in meta.get('pod_names',{}).get('stdout','').splitlines() if len(parts:=line.split())==3 and parts[0]!='UID'}
out=[]
for group,v in b['cgroups'].items():
    if group not in a['cgroups']:continue
    old=a['cgroups'][group];x=dict(path=group)
    match=re.search(r'pod([0-9a-f_]{32,36})(?=\.slice)',group)
    if match:x['pod']=names.get(match[1].replace('_','-'))
    for kind in ('memory','io','cpu'):
        before=psi(old[kind+'.pressure']);after=psi(v[kind+'.pressure'])
        x[kind+'_psi_avg10']=after.get('some_avg10')
        x[kind+'_stall_delta_us']=after.get('some_total',0)-before.get('some_total',0)
    before=flat(old['memory.events.local']);after=flat(v['memory.events.local'])
    x['memory_max_events_delta']=after.get('max',0)-before.get('max',0)
    x['memory_high_events_delta']=after.get('high',0)-before.get('high',0)
    for k in ('memory.current','memory.max'):
        try:x[k+'_mib']=float(v[k])/1048576
        except ValueError:x[k+'_mib']=None
    relevant=x['io_stall_delta_us']>0 if '--io' in sys.argv else x['memory_stall_delta_us']>0 or x['memory_max_events_delta']>0 or x['memory_high_events_delta']>0
    if relevant:out.append(x)
out.sort(key=lambda r:r['io_stall_delta_us'] if '--io' in sys.argv else r['memory_stall_delta_us'],reverse=True)
print(json.dumps(dict(utc=b['utc'],interval_s=b['monotonic_start']-a['monotonic_start'],rows=out[:8]),indent=2))
