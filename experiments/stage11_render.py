"""Re-render verified descriptive tables without repeating raw-data processing."""
import sys,json
from pathlib import Path
from stage11_report import ROOT,sha,read,figures,markdown_report
base=Path(sys.argv[1]).resolve();capacity=Path(sys.argv[2]).resolve();supplement=Path(sys.argv[3]).resolve();out=base/'analysis'
assert read(out/'verification.json')['ok'] and read(out/'supplemental_verification.json')['ok']
for name,value in read(out/'artifact-manifest.json').items():assert sha(ROOT/name)==value,'artifact changed '+name
for name,value in read(base/'model-freeze.json')['sources'].items():assert sha(ROOT/'experiments'/name)==value
data={p.stem:read(p) for p in out.glob('*.json')}
data['supplemental_source']=supplement
(out/'source/stage11_report.py').write_bytes((ROOT/'experiments/stage11_report.py').read_bytes())
(out/'source/stage11_render.py').write_bytes(Path(__file__).read_bytes())
boundary=read(capacity/'capacity-frozen.json');validation=read(out/'capacity_validation.json')
figures(out,data,base,boundary);markdown_report(out,data,base,capacity,boundary,validation)
print('Rendered verified tables; model and primary scores unchanged.')
