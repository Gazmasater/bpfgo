"""Build isolated diagnostics; original application and Stage 9-11 files are read-only."""
import json,shutil,subprocess,hashlib,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
SRC=ROOT/'experiments/stage12_app'
SRC.mkdir(exist_ok=True)
original=ROOT.parent/'kind-go-lab'
for name in ('go.mod','go.sum'):shutil.copy2(original/name,SRC/name)
lab=SRC/'cmd/lab';lab.mkdir(parents=True,exist_ok=True)
hashes={}
for p in (original/'cmd/lab').glob('*.go'):
    hashes[p.name]=hashlib.sha256(p.read_bytes()).hexdigest()
    if not p.name.endswith('_test.go'):shutil.copy2(p,lab/p.name)
main=lab/'main.go';s=main.read_text()
s=s.replace('db.SetConnMaxLifetime(5 * time.Minute)','db.SetConnMaxLifetime(stage12Lifetime())')
s=s.replace('mux := http.NewServeMux()','mux := http.NewServeMux()\n\tstage12Diagnostics(mux, db)')
s=s.replace('Addr: ":8080"','Addr: stage12Address()')
main.write_text(s)
shutil.copy2(ROOT/'experiments/stage12_diagnostics.go',lab/'stage12_diagnostics.go')
(BASE/'application-original-sha256.json').write_text(json.dumps(hashes,indent=2)+'\n')
BIN=ROOT/'bin/stage12';BIN.mkdir(parents=True,exist_ok=True)
if (BASE/'build.json').exists():
    old=json.loads((BASE/'build.json').read_text());archive=BASE/('build-'+old['binaries']['probe'][:12]+'.json')
    if not archive.exists():shutil.copy2(BASE/'build.json',archive)
clock=(ROOT/'cmd/stage11clock/main.go').read_text()
clock=clock.replace('"os/exec"','"os/exec"\n "path/filepath"')
clock=clock.replace('binary, err := os.ReadFile("/bpfgo-faultload")','exe, err := os.Executable()\n if err != nil { return err }; driverPath := filepath.Join(filepath.Dir(exe), "load")\n binary, err := os.ReadFile(driverPath)')
clock=clock.replace('exec.Command("/bpfgo-faultload", args...)','exec.Command(driverPath, args...)')
(ROOT/'experiments/stage12_clock.go').write_text(clock)
env=dict(os.environ,CGO_ENABLED='0')
for target,source in (('lab','./cmd/lab'),('probe',str(ROOT/'experiments/stage12_probe.go')),('clock',str(ROOT/'experiments/stage12_clock.go'))):
    subprocess.run(['go','build','-trimpath','-o',str(BIN/target),source],cwd=SRC,env=env,check=True)
shutil.copy2(ROOT/'bin/stage11/stage11load',BIN/'load')
(BIN/'Dockerfile').write_text('FROM scratch\nCOPY lab /lab\nCOPY probe /probe\nCOPY load /load\nCOPY clock /clock\nUSER 65532:65532\nENTRYPOINT ["/lab"]\n')
subprocess.run(['docker','build','-t','go-lab:stage12',str(BIN)],check=True)
subprocess.run(['kind','load','docker-image','go-lab:stage12','--name','go-lab'],check=True)
provenance=dict(original_source_sha256=hashes,go=subprocess.check_output(['go','version'],text=True),
    binaries={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in BIN.iterdir() if p.name!='Dockerfile'},
    image=json.loads(subprocess.check_output(['docker','image','inspect','go-lab:stage12'],text=True))[0]['Id'])
(BASE/'build.json').write_text(json.dumps(provenance,indent=2)+'\n')
snapshot=BASE/('source-'+provenance['binaries']['probe'][:12]);snapshot.mkdir(exist_ok=True)
for p in (ROOT/'experiments').glob('stage12*.go'):shutil.copy2(p,snapshot/p.name)
for p in lab.glob('*.go'):shutil.copy2(p,snapshot/p.name)
shutil.copy2(BASE/'build.json',snapshot/'build.json')
print('STAGE12_BUILD_OK',BASE,flush=True)
