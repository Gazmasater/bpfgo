"""Read exact original image binary metadata through a stopped owned container."""
import hashlib,json,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
name='s12-'+BASE.name[-6:]+'-original-binary-audit'
def call(*args):return subprocess.check_output(args,text=True)
image=json.loads(call('docker','image','inspect','go-lab:stage10'))[0]
try:
    call('docker','create','--name',name,'--label','stage12-owner='+BASE.name,'go-lab:stage10')
    path=BASE/'original-stage10-lab'
    call('docker','cp',name+':/lab',str(path))
    result=dict(image_id=image['Id'],binary_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        build_info=call('go','version','-m',str(path)),source_dockerfile=(ROOT.parent/'kind-go-lab/Dockerfile').read_text(),
        note='Container was created but never started; original application and cluster unchanged.')
    (BASE/'original-runtime-audit.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
finally:
    current=json.loads(call('docker','inspect',name))[0]
    assert current['Config']['Labels']['stage12-owner']==BASE.name
    call('docker','rm',name)
