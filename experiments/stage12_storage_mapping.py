"""Read-only mapping of guest block-device and page-size evidence."""
import datetime,json,subprocess
from stage12_summarize import BASE

commands={
    'page_size':['getconf','PAGESIZE'],
    'block_devices':['lsblk','-J','-o','NAME,MAJ:MIN,SIZE,TYPE,FSTYPE,MOUNTPOINTS'],
    'root_mount':['findmnt','-J','-T','/','-o','TARGET,SOURCE,FSTYPE'],
    'docker_storage':['docker','info','--format','{{.DockerRootDir}} {{.OperatingSystem}} {{.KernelVersion}}'],
}
now=datetime.datetime.now(datetime.timezone.utc);results={}
for name,args in commands.items():
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=15)
        results[name]=dict(returncode=value.returncode,stdout=value.stdout,stderr=value.stderr)
    except Exception as error:results[name]=dict(error=repr(error))
path=BASE/'host-snapshots'/('storage-map-'+now.strftime('%Y%m%d-%H%M%S')+'.json')
assert not path.exists()
path.write_text(json.dumps(dict(utc=now.isoformat(),read_only=True,results=results),indent=2)+'\n')
print(path);print(json.dumps(results))
