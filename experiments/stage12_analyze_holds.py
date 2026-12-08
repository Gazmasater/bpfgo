"""Offline analysis of all nine real holds, including the verified failed run."""
import json,subprocess,sys
from pathlib import Path
from stage12_status import ready
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
jobs=json.loads((ROOT/'experiments/stage12-hold-plan.json').read_text())['jobs']
assert all(ready(BASE/j['name']) for j in jobs)
with (BASE/'hold-analysis.log').open('x') as output:
    for script,args in [('stage12_analyze.py',[str(BASE/j['name']) for j in jobs]),('stage12_summarize.py',[]),('stage12_mechanisms.py',[])]:
        subprocess.run([sys.executable,'-u','experiments/'+script,*args],cwd=ROOT,stdout=output,stderr=subprocess.STDOUT,check=True)
print('ALL_NINE_HOLDS_ANALYZED',flush=True)
