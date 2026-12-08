"""Reuse the exact PostgreSQL image in kind; prepare identical native binaries."""
import json,os,stat,subprocess,shutil
from pathlib import Path
from stage12_run import BASE,ROOT,cmd,NODE,save
runtime=Path('/var/lib/bpfgo-stage12/runtime');runtime.mkdir(parents=True,exist_ok=True)
image='docker.io/library/postgres:17.7-alpine'
info=json.loads(cmd('docker','exec',NODE,'crictl','images','-o','json'))
save(BASE/'postgres-kind-image.json',next(x for x in info['images'] if image in x['repoTags']))
if subprocess.run(['docker','image','inspect','postgres:17.7-alpine'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
    fixed=next(x for x in info['images'] if image in x['repoTags'])['repoDigests'][0]
    # The node's imported image lacks an exportable multi-platform manifest.
    # Fetch the already recorded digest, never a floating PostgreSQL tag.
    print(cmd('docker','pull','--platform','linux/amd64',fixed,timeout=240),flush=True)
    cmd('docker','tag',fixed,'postgres:17.7-alpine')
save(BASE/'postgres-docker-image.json',json.loads(cmd('docker','image','inspect','postgres:17.7-alpine')))
native=runtime/'postgres-rootfs'
if not native.exists():
    name='s12-postgres-runtime-extract';cmd('docker','create','--name',name,'--label','stage12-owner='+BASE.name,'postgres:17.7-alpine')
    try:cmd('docker','export','--output',runtime/'postgres-rootfs.tar',name,timeout=120)
    finally:cmd('docker','rm',name)
    native.mkdir();cmd('tar','-xf',runtime/'postgres-rootfs.tar','-C',native,timeout=120)
    for path,minor in (('null',3),('zero',5),('random',8),('urandom',9)):
        p=native/'dev'/path
        if not p.exists():os.mknod(p,stat.S_IFCHR|0o666,os.makedev(1,minor))
        os.chmod(p,0o666)
    (native/'dev/shm').mkdir(exist_ok=True);os.chmod(native/'dev/shm',0o1777)
    (native/'stage12').mkdir();os.chown(native/'stage12',70,70)
    (native/'stage12/password').write_text('stage12-local-lab\n');os.chown(native/'stage12/password',70,70);os.chmod(native/'stage12/password',0o600)
print(cmd('chroot',native,'/usr/local/bin/postgres','--version'),flush=True)
save(BASE/'native-runtime.json',dict(root=str(native),description='Same PostgreSQL image filesystem used via chroot by native WSL2 processes; no Docker container or network/PID namespace for the server',version=cmd('chroot',native,'/usr/local/bin/postgres','--version')))
