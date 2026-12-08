"""Read the kernel clock-tick scale and clock offset; never change time settings."""
import datetime,json,os,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
path=BASE/'platform-clock-reference.json'
assert not path.exists(),'Keep the original reference'
before=time.clock_gettime_ns(time.CLOCK_MONOTONIC)
boot=time.clock_gettime_ns(time.CLOCK_BOOTTIME)
after=time.clock_gettime_ns(time.CLOCK_MONOTONIC)
value=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),clock_ticks_per_second=os.sysconf('SC_CLK_TCK'),
    boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
    boottime_minus_monotonic_lower_s=(boot-after)/1e9,boottime_minus_monotonic_upper_s=(boot-before)/1e9,
    method='Read-only sysconf and bracketed clock_gettime calls. Independent wsl-clocks segments retain earlier/later BOOTTIME and MONOTONIC observations.')
path.write_text(json.dumps(value,indent=2)+'\n');print(json.dumps(value))
