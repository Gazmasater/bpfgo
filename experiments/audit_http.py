import json
from pathlib import Path
from collections import Counter,defaultdict
import sys

directory=Path(sys.argv[1])
result={}
for path in directory.glob('requests-*.jsonl'):
    n=int(path.stem.split('-')[1]);counts=Counter();buckets=defaultdict(Counter)
    for line in path.read_text().splitlines():
        r=json.loads(line);status=str(r['status']);error=r.get('error','')
        if error:status='canceled' if 'context canceled' in error else error
        counts[status]+=1;buckets[int(r['elapsed_seconds']//20)*20][status]+=1
    d=json.loads((directory/f'live-{n}.json').read_text())
    windows=[]
    for f in d['frames']:
        total=Counter()
        for c in f['window']['counts']:total.update(c)
        windows.append(dict(seq=f['window']['sequence'],phase=f['phase'],trial=f['trial'],scored=f['scored'],elapsed=f['elapsed'],counts=total))
    result[n]=dict(http=dict(counts),buckets={k:dict(v) for k,v in buckets.items()},windows=windows)
(directory/'http-audit.json').write_text(json.dumps(result,indent=2))
for n,data in result.items():
    print(n,data['http']);print(data['buckets'])
    for w in data['windows']:print(w['seq'],w['phase'],w['trial'],w['counts']['established'],w['counts']['errors'],round(w['elapsed'],1))
