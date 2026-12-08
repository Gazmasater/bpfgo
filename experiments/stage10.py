"""Stage 10 interventions on the frozen stage-9 measurement pipeline."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import random
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from stage9 import TelemetryExperiment, driver_pod
from overload_live import ROOT, PLAN7, command, save, NODE, now, metrics, cpu
from stage10_features import measurement
from stage10_diagnose import BlindMonitor

def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def append(path,value):
    with path.open('a') as out: out.write(json.dumps(value)+'\n')

class ResponseExperiment(TelemetryExperiment):
    def __init__(self,plan):
        super().__init__(plan)
        save(self.base/'stage10-plan.json',plan)
        self.function_created=False
        self.extension_created=False
        self.model=None

    def prepare(self):
        checks=[]; stable=0
        for attempt in range(12):
            try:
                command('kubectl','--kubeconfig',self.kubeconfig,'--request-timeout=8s','get','--raw','/readyz',timeout=10)
                stable+=1; checks.append(dict(t=time.monotonic(),ok=True))
            except Exception as e:
                stable=0; checks.append(dict(t=time.monotonic(),ok=False,error=str(e)))
            save(self.base/'preflight.json',checks)
            if stable>=3: break
            time.sleep(2)
        else: raise RuntimeError('Kubernetes failed repeated readiness checks before mutation')
        # Snapshot before any mutation. PostgreSQL configuration is unchanged.
        self.original['api']=json.loads(self.kube('get','deployment','api','-o','json'))['spec']
        self.original['postgres']=json.loads(self.kube('get','statefulset','postgres','-o','json'))['spec']['template']
        self.original['monitor']=json.loads(self.kube('get','daemonset','bpfgo','-o','json'))['spec']['template']
        self.original['dns_replicas']=json.loads(command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','get','deployment','coredns','-o','json'))['spec']['replicas']
        save(self.base/'original.json',self.original)
        present=self.kube('exec','postgres-0','--','psql','-U','lab','-d','lab','-At','-c',"SELECT count(*) FROM pg_extension WHERE extname='pg_stat_statements'").strip()
        if present!='0': raise RuntimeError('pg_stat_statements already exists; refusing to alter existing instrumentation')
        pg=copy.deepcopy(self.original['postgres'])
        pg['spec']['containers'][0]['args'] += ['-c','shared_preload_libraries=pg_stat_statements','-c','pg_stat_statements.track=top']
        self.template_patch('statefulset','postgres',pg); self.rollout('statefulset/postgres')
        self.kube('exec','postgres-0','--','psql','-v','ON_ERROR_STOP=1','-U','lab','-d','lab','-c','CREATE EXTENSION pg_stat_statements')
        self.extension_created=True; save(self.base/'extension-created.json',dict(created=True))
        self.postgres=json.loads(self.kube('get','service','postgres','-o','json'))['spec']['clusterIP']
        self.pg_uid=json.loads(self.kube('get','service','postgres','-o','json'))['metadata']['uid']
        self.node_uid=json.loads(self.kube('get','node',NODE,'-o','json'))['metadata']['uid']
        self.node('mkdir','-p',self.remote)
        for name in ('faultguard','faultload','metricsprobe'):
            command('docker','cp',ROOT/'bin'/('bpfgo-'+name),f'{NODE}:/usr/local/bin/bpfgo-{name}')
            self.node('chmod','755','/usr/local/bin/bpfgo-'+name)
        # CREATE (not OR REPLACE) refuses an existing object owned by another run.
        self.kube('exec','-i','postgres-0','--','psql','-v','ON_ERROR_STOP=1','-U','lab','-d','lab',input=(ROOT/'experiments/stage10-server.sql').read_text())
        self.function_created=True
        save(self.base/'function-created.json',dict(created=True))

    def configure_case(self,idle):
        template=copy.deepcopy(self.original['api']['template'])
        c=next(c for c in template['spec']['containers'] if c['name']=='api')
        c['image']=self.stage_plan['api_image']; c['imagePullPolicy']='Never'
        c['env']=[v for v in c['env'] if v['name'] not in ('DB_MAX_OPEN_CONNS','DB_MAX_IDLE_CONNS','LAB_EXPERIMENT_STAGE10')]
        c['env'] += [dict(name='DB_MAX_OPEN_CONNS',value=str(self.stage_plan['max_open'])),dict(name='DB_MAX_IDLE_CONNS',value=str(idle)),dict(name='LAB_EXPERIMENT_STAGE10',value='1')]
        template.setdefault('metadata',{}).setdefault('annotations',{})['bpfgo-stage10-case']=self.output.name
        self.template_patch('deployment','api',template); self.rollout('deployment/api')

    def control(self,pool=0,sql=0):
        acknowledgements=[]
        for target in self.targets:
            started=time.monotonic()
            result=json.loads(self.node('curl','-fsS','--max-time','5','-H','Content-Type: application/json','-X','POST',
                '--data-binary',json.dumps(dict(pool_ms=pool,sql_ms=sql,lease_seconds=self.stage_plan['lease_seconds'])),
                f"http://{target['ip']}:8080/experiment"))
            acknowledgements.append(dict(uid=target['pod_uid'],started=started,completed=time.monotonic(),result=result))
        return acknowledgements

    def collect(self,seconds):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            time.sleep(max(0,self.previous['monotonic']+self.stage_plan['sample_seconds']-time.monotonic()))
            current=self.sample(); self.sequence+=1
            server=self.server_sample()
            old=self.features(self.previous,current,self.sequence)
            f=measurement(self.previous,current,old,(self.previous_server,server))
            append(self.output/'stage9-features.jsonl',old)
            append(self.output/'measurements.jsonl',f)
            if self.monitor is not None:
                prediction=self.monitor.step(f); prediction['emitted_t']=time.monotonic(); prediction['emitted_utc']=now()
                append(self.output/'predictions.jsonl',prediction)
            self.previous=current
            self.previous_server=server

    def sample(self):
        # Preserve stage9 payloads/features/validity while reducing API-server
        # exec-session churn: read all PostgreSQL-local sources in one query.
        started=time.monotonic()
        def pg():
            a=time.monotonic()
            value=json.loads(self.kube('exec','postgres-0','--','psql','-U','lab','-d','lab','-At','-c',(ROOT/'experiments/stage10-snapshot.sql').read_text()))
            value['server'].update(started=a,t=time.monotonic(),error=None)
            return value
        calls={'apps':lambda:json.loads(self.node('/usr/local/bin/bpfgo-metricsprobe',self.remote+f'/targets-{self.n}.json')),
               'ebpf':lambda:json.loads(self.snapshot('pods')),'bundle':pg}
        result={}; errors=[]
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending={name:pool.submit(fn) for name,fn in calls.items()}
            for name,f in pending.items():
                try: result[name]=f.result()
                except Exception as e: errors.append(name+':'+str(e))
        bundle=result.pop('bundle',{})
        result.update(pg=bundle.get('pg',{}),pg_cpu=cpu(bundle.get('pg_cpu_text','')),tcp=bundle.get('tcp',''),
                      observed_at=now(),monotonic=time.monotonic(),scrape_seconds=time.monotonic()-started,errors=errors)
        result['apps_parsed']={s['uid']:metrics(s['metrics']) for s in result.get('apps',[]) if not s.get('error')}
        result['tcp_established']=sum(len(p)>3 and p[1].endswith(':1538') and p[3]=='01' for line in result['tcp'].splitlines() if (p:=line.split()))
        self.latest_server=bundle.get('server',dict(started=started,t=result['monotonic'],error='PostgreSQL bundle unavailable'))
        append(self.output/'raw.jsonl',result)
        return result

    def server_sample(self):
        result=self.latest_server
        append(self.output/'server.jsonl',result); return result

    def case(self,number,split,scenario,rep,amplitudes):
        p=self.stage_plan
        name=f'run-{number:03d}'
        self.output=self.base/name; self.output.mkdir(); self.remote=self.remote_base+'/'+name
        save(self.output/'assignment.json',dict(split=split,scenario=scenario,repeat=rep,amplitudes=amplitudes))
        self.configure(name)
        sandboxes=json.loads(self.node('crictl','pods','--namespace','go-lab','--name','api','-o','json'))['items']
        for target in self.targets:
            s=next(s for s in sandboxes if s['metadata']['uid']==target['pod_uid'] and s['state']=='SANDBOX_READY')
            target['sandbox_pid']=json.loads(self.node('crictl','inspectp',s['id']))['info']['pid']
        save(self.output/'targets.json',self.targets)
        self.calibrate('clock.json')
        driver='bpfgo-load-'+self.base.name.removeprefix('live-')+'-'+name
        self.driver_pods.append(driver)
        self.kube('create','-f','-',input=json.dumps(dict(apiVersion='v1',kind='ConfigMap',metadata=dict(name=driver,namespace='go-lab'),data={'targets.json':json.dumps(self.targets)})))
        # Extra bounded tail covers setup and faultguard acknowledgements. Actual
        # measured intervals, not this scheduling budget, define analysis windows.
        load_plan=dict(p,duration_seconds=int(p['baseline_seconds']+len(amplitudes)*(p['pulse_seconds']+p['recovery_seconds']+6)+10))
        manifest=driver_pod(driver,p['driver_image'],load_plan)
        save(self.output/'driver-pod-manifest.json',manifest)
        self.kube('create','-f','-',input=json.dumps(manifest))
        self.kube('wait','--for=condition=Ready','pod/'+driver,'--timeout=60s',timeout=65)
        time.sleep(p['start_delay_seconds']+2)
        self.previous=self.sample(); self.previous_server=self.server_sample(); self.sequence=0
        if 'pending_diagnostics' not in self.previous['ebpf']: raise RuntimeError('stage9 collector missing')
        self.monitor=BlindMonitor(self.model,p) if self.model else None
        self.collect(p['baseline_seconds'])
        from stage10_analysis import monotonic_origin
        early=[json.loads(line) for line in self.kube('logs',driver,'--tail=-1').splitlines()]
        anchor=monotonic_origin(early); save(self.output/'clock-anchor-baseline.json',anchor)
        if anchor['uncertainty']>p['maximum_anchor_uncertainty_seconds']: raise RuntimeError('monotonic clock anchor too wide before intervention')
        if not anchor['origin']<=self.previous['monotonic']<=anchor['origin']+load_plan['duration_seconds']: raise RuntimeError('sampler/driver monotonic epochs disagree')
        measured=[json.loads(line) for line in (self.output/'measurements.jsonl').read_text().splitlines()]
        if sum(r['reliable'] for r in measured)<p['baseline_windows']: raise RuntimeError('insufficient reliable baseline before intervention')
        for pulse,amplitude in enumerate(amplitudes):
            started=time.monotonic()
            ack=self.control(pool=amplitude if scenario=='pool' else 0,sql=amplitude if scenario=='sql' else 0)
            leases=self.inject(self.targets,'delay',f'pulse-{pulse}',amplitude,p['lease_seconds']) if scenario=='tcp' else []
            event=dict(pulse=pulse,amplitude_ms=amplitude,started=started,applied=time.monotonic(),ack=ack,leases=leases)
            append(self.output/'interventions.jsonl',dict(event='apply',**event))
            self.collect(p['pulse_seconds'])
            started=time.monotonic()
            if leases: self.restore_leases(leases)
            ack=self.control()
            append(self.output/'interventions.jsonl',dict(event='remove',pulse=pulse,started=started,completed=time.monotonic(),ack=ack))
            self.collect(p['recovery_seconds'])
        self.calibrate('clock-end.json')
        self.kube('wait','--for=jsonpath={.status.phase}=Succeeded','pod/'+driver,'--timeout=100s',timeout=105)
        logs=self.kube('logs',driver,'--tail=-1',timeout=60)
        (self.output/'wrapped-requests.jsonl').write_text(logs)
        records=[json.loads(line) for line in logs.splitlines()]
        (self.output/'requests.jsonl').write_text(''.join(r['line']+'\n' for r in records if r['kind']=='request'))
        save(self.output/'driver-pod-state.json',json.loads(self.kube('get','pod',driver,'-o','json')))
        save(self.output/'pods-after.json',json.loads(self.kube('get','pods','-l','app=api','-o','json')))
        self.stop_drivers()
        # Seal every case; later analysis must verify these hashes.
        save(self.output/'manifest.json',{f.name:digest(f) for f in self.output.iterdir() if f.is_file()})
        self.completed.append(name); save(self.base/'completed.json',self.completed)
        self.event('case_completed',name=name,split=split,scenario=scenario,completed=len(self.completed))

    def run(self):
        paths=['experiments/stage10.py','experiments/stage10_features.py','experiments/stage10_diagnose.py','experiments/stage10_analysis.py','experiments/stage10_report.py','experiments/stage10-server.sql','docs/stage10.md','experiments/stage9.py','experiments/overload_live.py','experiments/live.py','experiments/overload.py','scripts/fault_experiment.py','cmd/faultload/main.go','cmd/faultguard/main.go','cmd/stage10clock/main.go','deploy/Dockerfile.stage10clock']
        paths += [p.relative_to(ROOT).as_posix() for p in (ROOT/'internal/kubemetrics').glob('*.go')]
        paths += ['experiments/stage10-snapshot.sql']
        paths += [p.relative_to(ROOT).as_posix() for p in (ROOT/'internal/ebpf').rglob('*.[ch]')]
        hashes={}
        for path in paths:
            target=self.base/'source'/path; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes((ROOT/path).read_bytes()); hashes[path]=digest(target)
        for file in (ROOT.parent/'kind-go-lab/cmd/lab').glob('*.go'):
            target=self.base/'source/kind-go-lab'/file.name; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(file.read_bytes()); hashes['kind-go-lab/'+file.name]=digest(target)
        save(self.base/'provenance.json',dict(source_sha256=hashes,plan_sha256=digest(self.base/'stage10-plan.json'),driver_sha256=digest(ROOT/'bin/bpfgo-faultload'),images={p:command('docker','image','inspect',p,'--format','{{.Id}}').strip() for p in [self.stage_plan['api_image'],self.stage_plan['driver_image'],self.stage_plan['monitor_image']]}))
        self.prepare()
        rng=random.Random(self.stage_plan['seed']); jobs=[]
        for split,n in [('calibration',self.stage_plan['calibration_repeats']),('test',self.stage_plan['test_repeats'])]:
            block=[(split,s,r) for r in range(n) for s in self.stage_plan['scenarios']]; rng.shuffle(block)
            for split,s,r in block:
                amplitudes=self.stage_plan['amplitudes_ms'][:]; rng.shuffle(amplitudes); jobs.append((split,s,r,amplitudes))
        save(self.base/'order.json',jobs)
        # Fresh reproductions freeze the missing-data scoring amendment before
        # collecting any case. The original live series froze it on calibration.
        command(sys.executable,ROOT/'experiments/freeze_stage10_scoring.py',self.base)
        for number,(split,s,r,amplitudes) in enumerate(jobs):
            if split=='test' and self.model is None:
                from stage10_analysis import calibrate
                self.model=calibrate(self.base)
                save(self.base/'frozen-model.json',self.model)
                save(self.base/'model-freeze.json',dict(utc=now(),t=time.monotonic(),sha256=digest(self.base/'frozen-model.json'),completed=self.completed[:]))
            self.case(number,split,s,r,amplitudes)

    def cleanup(self):
        # Existing stage9 restoration also restores leased qdiscs and templates.
        super().cleanup()
        if self.function_created:
            self.kube('exec','postgres-0','--','psql','-v','ON_ERROR_STOP=1','-U','lab','-d','lab','-c','DROP FUNCTION bpfgo_stage10_item(integer,double precision)')
            save(self.base/'function-cleanup.json',dict(ok=True))
        if self.extension_created:
            self.kube('exec','postgres-0','--','psql','-v','ON_ERROR_STOP=1','-U','lab','-d','lab','-c','DROP EXTENSION pg_stat_statements')
            save(self.base/'extension-cleanup.json',dict(ok=True))

    def stop_drivers(self):
        for name in self.driver_pods:
            suffix=name.removeprefix('bpfgo-load-'+self.base.name.removeprefix('live-')+'-')
            directory=self.base/suffix
            if directory.is_dir() and not (directory/'requests.jsonl').is_file():
                try: (directory/'requests.partial.jsonl').write_text(self.kube('logs',name,'--tail=-1',timeout=15))
                except Exception as e: save(directory/'partial-log-error.json',dict(error=str(e)))
        super().stop_drivers()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--plan',type=Path,default=ROOT/'experiments/stage10-plan.json')
    parser.add_argument('--restore-only',type=Path)
    args=parser.parse_args()
    if args.restore_only:
        directory=args.restore_only.resolve()
        if directory.parent!=(ROOT/'experiments/results').resolve() or not (directory/'stage10-plan.json').is_file(): parser.error('expected stage10 results directory')
        run=ResponseExperiment.__new__(ResponseExperiment)
        run.base=run.output=directory; run.remote_base=run.remote='/run/bpfgo-faults/'+directory.name
        run.kubeconfig=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
        run.original=json.loads((directory/'original.json').read_text()); run.leases=[]; run.load_path=None
        run.started=time.monotonic(); run.node_driver=None
        run.function_created=(directory/'function-created.json').is_file() and not (directory/'function-cleanup.json').is_file()
        run.extension_created=(directory/'extension-created.json').is_file() and not (directory/'extension-cleanup.json').is_file()
        prefix='bpfgo-load-'+directory.name.removeprefix('live-')+'-'
        resources=json.loads(run.kube('get','pods,configmaps','-o','json'))['items']
        run.driver_pods=sorted({p['metadata']['name'] for p in resources if p['metadata']['name'].startswith(prefix)})
        # Leases expire within 60s even if the orchestrator disappears. Recover
        # only this run's explicit paths, never scan/delete unrelated netns rules.
        for file in directory.glob('run-*/interventions.jsonl'):
            for line in file.read_text().splitlines():
                for lease in json.loads(line).get('leases',[]):
                    try:
                        if run.lease_state(lease)['phase']=='applied': run.leases.append(lease)
                    except RuntimeError: pass
        run.cleanup(); raise SystemExit(0)
    run=ResponseExperiment(json.loads(args.plan.read_text()))
    signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try: run.run()
    except BaseException as e: run.event('aborted',error=repr(e)); raise
    finally: run.cleanup()
    print('STAGE10_RESULT '+str(run.base),flush=True)
