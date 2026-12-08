"""Read-only evidence for automatic OS maintenance, without interrupting updates."""
import datetime,json,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
jobs={
 'upgrade_state':['systemctl','show','apt-daily-upgrade.service'],
 'update_state':['systemctl','show','apt-daily.service'],
 'timers':['systemctl','list-timers','--all','apt-daily*'],
 'upgrade_journal':['journalctl','-u','apt-daily-upgrade.service','--since','2026-12-06 02:00:00 UTC','--no-pager','-o','short-iso-precise'],
 'update_journal':['journalctl','-u','apt-daily.service','--since','2026-12-06 02:00:00 UTC','--no-pager','-o','short-iso-precise'],
 'timezone':['timedatectl'],
 'unattended_log':['tail','-n','100','/var/log/unattended-upgrades/unattended-upgrades.log']}
out={}
for name,args in jobs.items():
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=15)
        out[name]=dict(returncode=value.returncode,stdout=value.stdout,stderr=value.stderr)
    except Exception as e:out[name]=dict(error=repr(e))
stamp=datetime.datetime.now(datetime.timezone.utc)
path=BASE/'host-snapshots'/('maintenance-'+stamp.strftime('%Y%m%d-%H%M%S')+'.json')
path.write_text(json.dumps(dict(utc=stamp.isoformat(),note='Read-only; no package command, service stop/restart or timer configuration change was issued.',results=out),indent=2)+'\n')
print(path)
for name in ('upgrade_state','update_state'):
    print(name)
    print('\n'.join(line for line in out[name].get('stdout','').splitlines() if line.startswith(('ActiveState=','SubState=','ExecMainStartTimestamp=','ExecMainPID=','Result='))))
for name in ('upgrade_journal','update_journal','unattended_log'):print(name+'\n'+'\n'.join(out[name].get('stdout','').splitlines()[-12:]))
