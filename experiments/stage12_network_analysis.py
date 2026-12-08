"""Preserve namespace scope when exporting late conntrack and socket observations."""
import json
from stage12_analyze import read,rows,csvsave,net,TCP_EXTENDED
from stage12_summarize import BASE

def sockstats(text):
    out={}
    for line in text.splitlines():
        if not line.startswith(('sockets:','TCP:','UDP:','UDPLITE:','RAW:','FRAG:')):continue
        fields=line.split()
        for i in range(1,len(fields)-1,2):
            try:out['socket_'+fields[0].rstrip(':')+'_'+fields[i]]=int(fields[i+1])
            except ValueError:pass
    return out

def conntrack_stats(text):
    lines=text.splitlines()
    head=next((i for i,line in enumerate(lines) if line.startswith('entries ')),None)
    if head is None:return {}
    names=lines[head].split();result={};cpu_rows=0
    for line in lines[head+1:]:
        parts=line.split()
        if len(parts)!=len(names):break
        try:values=[int(v,16) for v in parts]
        except ValueError:break
        cpu_rows+=1
        for key,value in zip(names,values):
            # entries is not a summable per-CPU event counter; use nf_conntrack_count.
            if key!='entries':result['ct_'+key]=result.get('ct_'+key,0)+value
    if cpu_rows:result['ct_cpu_rows']=cpu_rows
    return result

def main():
    path=BASE/'network-scope.jsonl';assert path.exists()
    metadata=read(BASE/'network-scope-method.json');output=[];previous={}
    for frame in rows(path):
        for namespace in ('ubuntu','kind_node'):
            row=dict(utc=frame['utc'],monotonic=frame['monotonic_start'],namespace=namespace,
                collection_seconds=frame['collection_seconds'])
            if namespace=='ubuntu':
                files=frame['ubuntu']
                count=files.get('/proc/sys/net/netfilter/nf_conntrack_count',{}).get('text')
                maximum=files.get('/proc/sys/net/netfilter/nf_conntrack_max',{}).get('text')
                text='\n'.join(v.get('text','') for k,v in files.items() if k.startswith('/proc/net/'))
                row['collection_errors']=json.dumps({k:v['error'] for k,v in files.items() if 'error' in v})
            else:
                limits=frame['node_limits'];values=limits.get('stdout','').splitlines()
                count,maximum=values if limits.get('returncode')==0 and len(values)==2 else (None,None)
                text=frame['node_counters'].get('stdout','')
                row['collection_errors']=json.dumps({k:frame[k].get('error') or frame[k].get('stderr') for k in ('node_limits','node_counters') if frame[k].get('returncode')!=0})
            for key,value in [('conntrack_count',count),('conntrack_max',maximum)]:
                try:row[key]=int(value)
                except (ValueError,TypeError):row[key]=None
            row['conntrack_fraction']=row['conntrack_count']/row['conntrack_max'] if row['conntrack_count'] is not None and row['conntrack_max'] else None
            counters=conntrack_stats(text);row.update(counters);row.update(sockstats(text))
            # Combined node text also contains sockstat/conntrack lines; select the
            # paired TcpExt header/value lines explicitly before parsing netstat.
            tcp_lines=[line for line in text.splitlines() if line.startswith('TcpExt:')]
            extra=net('\n'.join(tcp_lines))
            row.update({'tcp_'+name:extra.get('TcpExt:'+name) for name in TCP_EXTENDED})
            prior=previous.get(namespace,{})
            for key,value in list(row.items()):
                if key.startswith(('ct_','tcp_')) and key!='ct_cpu_rows':
                    a=prior.get(key);row[key+'_delta']=value-a if a is not None and value is not None and value>=a else None
            output.append(row);previous[namespace]=row
    csvsave(BASE/'analysis/network-scope.csv',output)
    summary=[]
    for namespace in ('ubuntu','kind_node'):
        selected=[r for r in output if r['namespace']==namespace]
        result=dict(namespace=namespace,samples=len(selected))
        for key in ('conntrack_count','conntrack_fraction','socket_TCP_tw','socket_TCP_inuse'):
            values=[r[key] for r in selected if r.get(key) is not None]
            result[key+'_max']=max(values) if values else None
        summary.append(result)
    csvsave(BASE/'analysis/network-scope-summary.csv',summary)
    (BASE/'analysis/network-scope-analysis-method.json').write_text(json.dumps(dict(metadata=metadata,
        method='No addition across namespaces. Conntrack per-CPU event counters are summed within their namespace; entries is deliberately not summed. Missing counters and resets have unknown deltas. First snapshot cumulative totals are not treated as new events. Socket fields are exported per namespace without assuming every field is namespace-local.',
        limitation='This collector began during scaling. It cannot retroactively establish conntrack occupancy during the original nine holds. Original per-case netstat/snmp counters provide a separate earlier TCP evidence source.'),indent=2)+'\n')
    print(json.dumps(summary))

if __name__=='__main__':main()
