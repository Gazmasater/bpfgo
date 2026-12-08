"""Read small network counters in two named namespaces; never flush conntrack."""
import datetime,hashlib,json,os,subprocess,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
FILES=('/proc/sys/net/netfilter/nf_conntrack_count','/proc/sys/net/netfilter/nf_conntrack_max',
       '/proc/net/stat/nf_conntrack','/proc/net/sockstat','/proc/net/netstat')

def command(args):
    start=time.monotonic()
    try:
        value=subprocess.run(args,capture_output=True,text=True,timeout=10)
        return dict(returncode=value.returncode,stdout=value.stdout,stderr=value.stderr,seconds=time.monotonic()-start)
    except Exception as e:return dict(error=repr(e),seconds=time.monotonic()-start)

def main():
    output=BASE/'network-scope.jsonl';assert not output.exists()
    source=Path(__file__).read_bytes();(BASE/'source-network-scope.py').write_bytes(source)
    meta=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),period_seconds=30,
        source_sha256=hashlib.sha256(source).hexdigest(),ubuntu_namespace=os.readlink('/proc/self/ns/net'),
        node_namespace=command(['docker','exec','go-lab-control-plane','readlink','/proc/self/ns/net']),
        purpose='Late read-only addition during scaling, before remaining long controls. Check accumulation/limits and TCP backlog counters without changing probes or flushing any network state.',
        scope='Ubuntu namespace and kind node namespace are separate observations. Neither is asserted to be the Docker Desktop outer host namespace. Some sockstat fields can be kernel-wide; do not sum namespace records.',paths=FILES)
    (BASE/'network-scope-method.json').write_text(json.dumps(meta,indent=2)+'\n')
    started=time.monotonic()
    with output.open('x',buffering=1) as f:
        while time.monotonic()-started<36000 and not (BASE/'stop-windows-monitor').exists():
            a=time.monotonic();cpu=time.process_time();local={}
            for path in FILES:
                try:local[path]=dict(text=Path(path).read_text())
                except OSError as e:local[path]=dict(error=str(e))
            limits=command(['docker','exec','go-lab-control-plane','cat',*FILES[:2]])
            counters=command(['docker','exec','go-lab-control-plane','cat',*FILES[2:]])
            f.write(json.dumps(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),monotonic_start=a,
                elapsed=a-started,collection_seconds=time.monotonic()-a,collector_cpu_seconds=time.process_time()-cpu,
                ubuntu=local,node_limits=limits,node_counters=counters))+'\n')
            time.sleep(max(0,30-(time.monotonic()-a)))
    print('NETWORK_SCOPE_COLLECTION_FINISHED',flush=True)

if __name__=='__main__':main()
