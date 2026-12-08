"""Independent WSL clock/CPU-environment evidence; never adjusts any clock."""
import argparse,json,time,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];base=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
p=argparse.ArgumentParser();p.add_argument('--segment',default='');p.add_argument('--hours',type=float,default=6);options=p.parse_args()
inventory={}
for name,command in [('timedatectl',['timedatectl']),('timesync',['timedatectl','timesync-status']),('clocksource',['cat','/sys/devices/system/clocksource/clocksource0/current_clocksource','/sys/devices/system/clocksource/clocksource0/available_clocksource'])]:
    r=subprocess.run(command,capture_output=True,text=True,timeout=10);inventory[name]=dict(returncode=r.returncode,stdout=r.stdout,stderr=r.stderr)
(base/('clock-environment'+options.segment+'.json')).write_text(json.dumps(inventory,indent=2)+'\n')
start=time.monotonic()
with (base/('wsl-clocks'+options.segment+'.jsonl')).open('a',buffering=1) as f:
    while time.monotonic()-start<options.hours*3600 and not (base/'stop-windows-monitor').exists():
        value=dict(utc=time.time(),monotonic=time.clock_gettime(time.CLOCK_MONOTONIC),raw=time.clock_gettime(time.CLOCK_MONOTONIC_RAW),boottime=time.clock_gettime(time.CLOCK_BOOTTIME),process_cpu=time.process_time())
        f.write(json.dumps(value)+'\n');time.sleep(5)
