#!/usr/bin/env python3
"""Frozen-plan pooling/ramp experiment. Restore the existing lab in finally."""
import copy
import argparse
import datetime as dt
import hashlib
import json
import random
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from live import Live, ROOT, save, command, NODE
from overload import Monitor

PLAN7=json.loads((ROOT/'experiments/overload-plan.json').read_text())
PG_SQL="""SELECT json_build_object(
'connections',count(*),'active',count(*) FILTER (WHERE state='active'),
'lock_waiters',count(*) FILTER (WHERE wait_event_type='Lock'),
'io_waiters',count(*) FILTER (WHERE wait_event_type='IO'),
'max_connections',current_setting('max_connections')::int)
FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()"""

def now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def metrics(text):
    result={}
    for line in text.splitlines():
        parts=line.split()
        if len(parts)==2 and not parts[0].startswith('#') and '{' not in parts[0]: result[parts[0]]=float(parts[1])
    return result
def cpu(text): return {k:int(v) for k,v in (line.split() for line in text.splitlines())}

def saved_load_paths(run):
    """A node reboot clears /run, but the saved Kubernetes configuration survives."""
    probe=subprocess.run(['docker','exec',NODE,'test','-d',run.remote],capture_output=True)
    if probe.returncode==0:
        return run.node('find',run.remote,'-maxdepth','2','-name','requests-*.jsonl.pid').splitlines()
    if probe.returncode!=1 or probe.stderr:
        raise RuntimeError('cannot inspect saved runtime directory')
    # Do not assume missing files imply a stopped generator if /run was removed
    # while the node was still running.
    processes=run.node('ps','-eo','args=')
    if any('bpfgo-faultload' in line and run.remote+'/' in line for line in processes.splitlines()):
        raise RuntimeError('saved runtime directory missing while its load process is still running')
    run.event('runtime_directory_missing',directory=run.remote,
              note='No matching load process; restoring saved configuration without recovering volatile request logs.')
    return []

class Ramp(Live):
    def __init__(self,plan=None):
        super().__init__()
        self.experiment_plan=copy.deepcopy(plan or PLAN7)
        self.base=self.output; self.remote_base=self.remote
        save(self.base/'overload-plan.json',self.experiment_plan)
        self.completed=[]

    def prepare(self):
        # Stage 7 does not depend on the older stage4 API image. Each case installs
        # its stage7 template below, after the original configuration is durable.
        self.original['api']=json.loads(self.kube('get','deployment','api','-o','json'))['spec']
        self.original['postgres']=json.loads(self.kube('get','statefulset','postgres','-o','json'))['spec']['template']
        self.original['dns_replicas']=json.loads(command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','get','deployment','coredns','-o','json'))['spec']['replicas']
        save(self.output/'original.json',self.original)
        template=copy.deepcopy(self.original['postgres'])
        template['spec']['containers'][0]['args']=['-c','shared_buffers=128MB','-c','max_connections=250']
        self.template_patch('statefulset','postgres',template); self.rollout('statefulset/postgres')
        self.postgres=json.loads(self.kube('get','service','postgres','-o','json'))['spec']['clusterIP']
        self.node('mkdir','-p',self.remote)
        for name in ('faultguard','faultload','metricsprobe'):
            command('docker','cp',ROOT/'bin'/('bpfgo-'+name),f'{NODE}:/usr/local/bin/bpfgo-{name}')
            self.node('chmod','755','/usr/local/bin/bpfgo-'+name)

    def stop_load(self):
        if not self.load_path: return
        p=subprocess.run(['docker','exec',NODE,'test','-f',self.load_path+'.pid'],capture_output=True)
        if p.returncode==0: self.node('/usr/local/bin/bpfgo-faultload','-stop',self.load_path)
        elif p.returncode!=1: raise RuntimeError('cannot inspect load process')
        time.sleep(3)
        (self.output/Path(self.load_path).name).write_text(self.node('cat',self.load_path))
        self.load_path=None

    def sample(self):
        start=time.monotonic()
        calls={
          'apps':lambda:json.loads(self.node('/usr/local/bin/bpfgo-metricsprobe',self.remote+f'/targets-{self.n}.json')),
          'ebpf':lambda:json.loads(self.snapshot('pods')),
          'pg':lambda:json.loads(self.kube('exec','postgres-0','--','psql','-U','lab','-d','lab','-At','-c',PG_SQL)),
          'pg_cpu':lambda:cpu(self.kube('exec','postgres-0','--','cat','/sys/fs/cgroup/cpu.stat')),
          'tcp':lambda:self.kube('exec','postgres-0','--','cat','/proc/net/tcp','/proc/net/tcp6'),
        }
        result={}; errors=[]
        with ThreadPoolExecutor(max_workers=5) as pool:
            pending={name:pool.submit(fn) for name,fn in calls.items()}
            for name,f in pending.items():
                try: result[name]=f.result()
                except Exception as e: errors.append(name+':'+str(e))
        result.update(observed_at=now(),monotonic=time.monotonic(),scrape_seconds=time.monotonic()-start,errors=errors)
        result['apps_parsed']={s['uid']:metrics(s['metrics']) for s in result.get('apps',[]) if not s.get('error')}
        result['tcp_established']=sum(len(p)>3 and p[1].endswith(':1538') and p[3]=='01' for line in result.get('tcp','').splitlines() if (p:=line.split()))
        with (self.output/'raw.jsonl').open('a') as f: f.write(json.dumps(result)+'\n')
        return result

    def features(self,previous,current,seq):
        seconds=current['monotonic']-previous['monotonic']
        reliable=not previous['errors'] and not current['errors'] and 0<seconds<=3*self.experiment_plan['sample_seconds']
        def delta(old,new,key):
            nonlocal reliable
            if key not in old or key not in new or new[key]<old[key]: reliable=False; return 0
            return new[key]-old[key]
        def ebpf(r):
            output={}
            for pod in r.get('ebpf',{}).get('pods',[]):
                series=[s for s in pod['services'] if s['service']['name']=='postgres' and s['service']['namespace']=='go-lab']
                if series: output[pod['pod_uid']]={k:sum(s[k] for s in series) for k in ('connect_attempts','connect_established','connect_errors','connect_duration_sum_seconds','connect_duration_count')}
            return output
        oldnet,newnet=ebpf(previous),ebpf(current)
        oldhealth=previous.get('ebpf',{}).get('health',{}); newhealth=current.get('ebpf',{}).get('health',{})
        if not oldhealth or not newhealth or any(newhealth.get(k)!=v for k,v in oldhealth.items() if k!='unattributed_events'): reliable=False
        pods=[]
        for target in self.targets:
            uid=target['pod_uid']; old=previous['apps_parsed'].get(uid,{}); new=current['apps_parsed'].get(uid,{})
            req=delta(old,new,'api_requests_total'); errors=delta(old,new,'api_errors_total')
            wait=delta(old,new,'api_db_wait_seconds_total'); waiting=delta(old,new,'api_db_wait_total')
            ac=delta(old,new,'api_db_acquire_seconds_count'); aq=delta(old,new,'api_db_acquire_seconds_sum')
            qc=delta(old,new,'api_db_query_roundtrip_seconds_count'); qs=delta(old,new,'api_db_query_roundtrip_seconds_sum')
            before,after=oldnet.get(uid,{}),newnet.get(uid,{})
            attempts=delta(before,after,'connect_attempts'); success=delta(before,after,'connect_established'); failed=delta(before,after,'connect_errors')
            samples=delta(before,after,'connect_duration_count'); duration=delta(before,after,'connect_duration_sum_seconds')
            pods.append(dict(uid=uid,dependency_uid=self.pg_uid,node_uid=self.node_uid,direction='outbound:postgres:5432',
                available=bool(old and new and before and after),requests=req,api_failures=errors,
                pool_wait_per_request=wait/max(1,req),pool_wait_seconds=wait,pool_wait_count=waiting,
                pool_in_use=new.get('api_db_in_use'),pool_idle=new.get('api_db_idle'),pool_open=new.get('api_db_open_connections'),
                acquire_seconds=aq/ac if ac else None,sql_seconds=qs/qc if qc else None,
                acquire_errors=delta(old,new,'api_db_acquire_errors_total'),query_errors=delta(old,new,'api_db_query_errors_total'),
                tcp_samples=samples,tcp_attempts=attempts,tcp_established=success,tcp_errors=failed,
                tcp_ms=1000*duration/samples if samples else None,tcp_error_fraction=failed/max(1,success+failed)))
        oldcpu,newcpu=previous.get('pg_cpu',{}),current.get('pg_cpu',{})
        usage=delta(oldcpu,newcpu,'usage_usec'); periods=delta(oldcpu,newcpu,'nr_periods'); throttled=delta(oldcpu,newcpu,'nr_throttled')
        pg=current.get('pg',{})
        if not pg: reliable=False
        return dict(sequence=seq,observed_at=current['observed_at'],seconds=seconds,reliable=reliable,pods=pods,
              pg_cpu_cores=usage/max(1,seconds*1e6),pg_throttled_fraction=throttled/max(1,periods),
              pg_connection_fraction=pg.get('connections',0)/max(1,pg.get('max_connections',0)),
              pg_active=pg.get('active'),tcp_established_gauge=current['tcp_established'],details=current)

    def configure_case(self,idle):
        template=copy.deepcopy(self.original['api']['template'])
        c=next(c for c in template['spec']['containers'] if c['name']=='api')
        c['image']='go-lab:stage7'
        c['env']=[v for v in c['env'] if v['name'] not in ('DB_MAX_OPEN_CONNS','DB_MAX_IDLE_CONNS')]
        c['env'] += [dict(name='DB_MAX_OPEN_CONNS',value=str(self.experiment_plan['max_open'])),dict(name='DB_MAX_IDLE_CONNS',value=str(idle))]
        if self.experiment_plan.get('restart_each_case'):
            template.setdefault('metadata',{}).setdefault('annotations',{})['bpfgo-experiment-case']=self.output.name
        self.template_patch('deployment','api',template); self.rollout('deployment/api')

    def run(self):
        self.prepare()
        self.pg_uid=json.loads(self.kube('get','service','postgres','-o','json'))['metadata']['uid']
        self.node_uid=json.loads(self.kube('get','node',NODE,'-o','json'))['metadata']['uid']
        plan=self.experiment_plan
        jobs=[(rep,idle) for rep in range(plan['repeats']) for idle in plan['max_idle_variants']]
        random.Random(plan['seed']).shuffle(jobs)
        save(self.base/'order.json',jobs)
        save(self.base/'provenance.json',dict(image=command('docker','image','inspect','go-lab:stage7','--format','{{.Id}}').strip(),
            source_sha256={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'experiments').glob('*.py')},
            driver_sha256=hashlib.sha256((ROOT/'bin/bpfgo-faultload').read_bytes()).hexdigest(),
            ebpf_sha256={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'internal/ebpf').rglob('*.[ch]')},
            plan_sha256=hashlib.sha256((self.base/'overload-plan.json').read_bytes()).hexdigest()))
        for rep,idle in jobs:
            name=f'repeat-{rep}-idle-{idle}'
            self.output=self.base/name; self.output.mkdir()
            self.remote=self.remote_base+'/'+name; self.node('mkdir','-p',self.remote)
            self.configure_case(idle); self.scale(plan['pods']); self.stop_load()
            # Check node versus sampler wall clocks; report resolution, not false precision.
            before=time.time(); node_time=float(self.node('date','+%s.%N').strip()); after=time.time()
            save(self.output/'clock.json',dict(node_minus_sampler_seconds=node_time-(before+after)/2,uncertainty_seconds=(after-before)/2))
            baseline=self.sample(); monitor=Monitor(plan['thresholds'])
            total=plan['step_seconds']*len(plan['rates_per_pod'])
            self.load_path=self.remote+'/requests-ramp.jsonl'
            self.event('ramp_start',repeat=rep,max_idle=idle,rates=plan['rates_per_pod'])
            command('docker','exec','-d',NODE,'/usr/local/bin/bpfgo-faultload','-targets',self.remote+f'/targets-{plan["pods"]}.json',
                    '-output',self.load_path,'-rates',','.join(map(str,plan['rates_per_pod'])),'-step',str(plan['step_seconds'])+'s','-duration',str(total)+'s',
                    '-workers',str(plan.get('workers_per_pod',16)),'-drain',str(plan.get('drain_seconds',0))+'s')
            start=time.monotonic(); seq=0
            while time.monotonic()-start<total+plan.get('drain_seconds',0):
                time.sleep(max(0,baseline['monotonic']+plan['sample_seconds']-time.monotonic()))
                current=self.sample(); seq+=1
                f=self.features(baseline,current,seq); f['ramp_seconds']=time.monotonic()-start
                prediction=monitor.step(f); prediction['emitted_utc']=now()
                with (self.output/'features.jsonl').open('a') as out: out.write(json.dumps(f)+'\n')
                with (self.output/'monitor.jsonl').open('a') as out: out.write(json.dumps(prediction)+'\n')
                self.event('sample',sequence=seq,reliable=f['reliable'],warning=prediction['warning'],reasons=prediction['reasons'],pg_cpu=f['pg_cpu_cores'],api_failures=sum(p['api_failures'] for p in f['pods']))
                baseline=current
            self.stop_load()
            (self.output/'api.log').write_text(self.kube('logs','-l','app=api','--prefix=true','--tail=-1',f'--max-log-requests={plan["pods"]}',timeout=60))
            (self.output/'postgres.log').write_text(self.kube('logs','postgres-0','--timestamps=true','--tail=-1',timeout=60))
            before=time.time(); node_time=float(self.node('date','+%s.%N').strip()); after=time.time()
            save(self.output/'clock-end.json',dict(node_minus_sampler_seconds=node_time-(before+after)/2,uncertainty_seconds=(after-before)/2))
            save(self.output/'pods-after.json',json.loads(self.kube('get','pods','-l','app=api','-o','json')))
            self.completed.append(name); save(self.base/'completed.json',self.completed)
        self.output=self.base; self.remote=self.remote_base

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore-only',type=Path)
    parser.add_argument('--plan',type=Path,help='optional separately frozen experiment plan')
    args=parser.parse_args()
    if args.restore_only:
        directory=args.restore_only.resolve()
        if directory.parent!=(ROOT/'experiments/results').resolve() or not directory.name.startswith('live-'):
            parser.error('expected a local experiments/results/live-* directory')
        run=Ramp.__new__(Ramp); run.kubeconfig=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
        run.base=run.output=directory; run.remote_base=run.remote='/run/bpfgo-faults/'+directory.name
        run.original=json.loads((directory/'original.json').read_text()); run.leases=[]; run.load_path=None; run.started=time.monotonic()
        paths=saved_load_paths(run)
        for path in paths:
            if not path.startswith(run.remote_base+'/'): raise RuntimeError('unexpected process path')
            run.output=directory/Path(path).parent.name
            if run.output.parent!=directory or not run.output.is_dir(): raise RuntimeError('unexpected case directory')
            run.load_path=path[:-4]; run.stop_load()
        run.output=directory; run.cleanup_live(); raise SystemExit(0)
    run=Ramp(json.loads(args.plan.read_text()) if args.plan else None)
    def stop(*_): raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,stop)
    try: run.run()
    except BaseException as e: run.event('aborted',error=repr(e)); raise
    finally:
        try: run.stop_load()
        finally:
            run.output=run.base; run.remote=run.remote_base
            run.cleanup_live()
    print('RESULT '+str(run.base),flush=True)
