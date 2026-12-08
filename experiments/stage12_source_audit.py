"""Read pinned driver/runtime code; copy exact relevant excerpts as evidence."""
import json,re,hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
files=[Path('/root/go/pkg/mod/github.com/jackc/pgx/v5@v5.7.6/pgconn/config.go'),
       Path('/root/go/pkg/mod/github.com/jackc/pgx/v5@v5.7.6/pgconn/pgconn.go'),
       Path('/root/go/pkg/mod/github.com/jackc/pgx/v5@v5.7.6/stdlib/sql.go'),
       Path('/usr/local/go/src/database/sql/sql.go')]
pattern=re.compile(r'BuildContextWatcherHandler|DeadlineContextWatcherHandler|asyncClose|SetConnMaxLifetime|expired\(|driver.ErrBadConn|ctx.Done\(\)')
out=[]
for p in files:
    lines=p.read_text().splitlines();indices=set()
    for i,line in enumerate(lines):
        if pattern.search(line):indices.update(range(max(0,i-5),min(len(lines),i+16)))
    out.append(dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest(),lines=[dict(line=i+1,text=lines[i]) for i in sorted(indices)]))
(BASE/'source-behavior-audit.json').write_text(json.dumps(out,indent=2)+'\n')
for x in out:
    print(x['path'])
    for r in x['lines']:
        if pattern.search(r['text']):print(str(r['line'])+': '+r['text'])
