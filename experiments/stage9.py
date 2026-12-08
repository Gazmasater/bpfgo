"""Paired node/Pod load placement experiment, restoring lab templates in finally."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import random
import signal
import subprocess
import time

from overload_live import Ramp, ROOT, PLAN7, command, save, NODE, now
from overload import Monitor


def driver_pod(name, image, plan):
    return dict(apiVersion='v1',kind='Pod',metadata=dict(name=name,namespace='go-lab',labels={'app':'bpfgo-load','bpfgo-run':name}),
        spec=dict(restartPolicy='Never',automountServiceAccountToken=False,
            activeDeadlineSeconds=plan['duration_seconds']+plan['start_delay_seconds']+60,
            terminationGracePeriodSeconds=5,
            securityContext=dict(runAsNonRoot=True,runAsUser=65532,runAsGroup=65532,seccompProfile=dict(type='RuntimeDefault')),
            containers=[dict(name='load',image=image,imagePullPolicy='Never',
                args=driver_args(plan,'/inputs/targets.json','-'),
                securityContext=dict(allowPrivilegeEscalation=False,readOnlyRootFilesystem=True,capabilities=dict(drop=['ALL'])),
                resources=dict(requests=dict(cpu='100m',memory='64Mi'),limits=dict(memory='256Mi')),
                volumeMounts=[dict(name='targets',mountPath='/inputs',readOnly=True)])],
            volumes=[dict(name='targets',configMap=dict(name=name))]))


def driver_args(plan,targets,output):
    return ['-targets',targets,'-output',output,'-rps',str(plan['rate_per_pod']),
        '-duration',f"{plan['duration_seconds']}s",'-start-delay',f"{plan['start_delay_seconds']}s",
        '-drain',f"{plan['drain_seconds']}s",'-workers',str(plan['workers_per_pod'])]


class TelemetryExperiment(Ramp):
    def __init__(self,plan):
        super().__init__(dict(plan,thresholds=PLAN7['thresholds']))
        self.stage_plan=plan
        self.driver_pods=[]
        self.node_driver=None
        save(self.base/'stage9-plan.json',plan)
        save(self.base/'completed.json',[])

    def prepare(self):
        super().prepare()
        self.original['monitor']=json.loads(self.kube('get','daemonset','bpfgo','-o','json'))['spec']['template']
        save(self.base/'original.json',self.original)
        self.pg_uid=json.loads(self.kube('get','service','postgres','-o','json'))['metadata']['uid']
        self.node_uid=json.loads(self.kube('get','node',NODE,'-o','json'))['metadata']['uid']

    def configure(self,name):
        template=copy.deepcopy(self.original['monitor'])
        template['spec']['containers'][0]['image']=self.stage_plan['monitor_image']
        template.setdefault('metadata',{}).setdefault('annotations',{})['bpfgo-stage9-case']=name
        self.template_patch('daemonset','bpfgo',template)
        self.rollout('daemonset/bpfgo')
        self.configure_case(self.stage_plan['max_idle'])
        n=self.stage_plan['pods']
        self.kube('scale','deployment/api',f'--replicas={n}'); self.rollout('deployment/api')
        pods=[p for p in json.loads(self.kube('get','pods','-l','app=api','-o','json'))['items'] if not p['metadata'].get('deletionTimestamp')]
        if len(pods)!=n or any(not all(s['ready'] for s in p['status']['containerStatuses']) for p in pods):
            raise RuntimeError('API Pod inventory is not ready')
        self.n=n
        self.targets=[dict(pod=p['metadata']['name'],pod_uid=p['metadata']['uid'],ip=p['status']['podIP'],
                           url=f"http://{p['status']['podIP']}:8080/api/items/1") for p in sorted(pods,key=lambda p:p['metadata']['uid'])]
        save(self.output/'pods-before.json',pods)
        save(self.output/'targets.json',self.targets)
        self.node('mkdir','-p',self.remote)
        command('docker','exec','-i',NODE,'tee',self.remote+f'/targets-{n}.json',input=json.dumps(self.targets))
        # Identical warmup for both placements; let its unmatched node events
        # expire before baseline. The collector already saw the API startup.
        self.node('/usr/local/bin/bpfgo-faultload','-targets',self.remote+f'/targets-{n}.json',
                  '-output',self.remote+'/warmup.jsonl','-rps','2','-duration','3s','-drain','4s',timeout=15)
        time.sleep(12)

    def calibrate(self,filename):
        a=time.time(); node_time=float(self.node('date','+%s.%N').strip()); b=time.time()
        save(self.output/filename,dict(node_minus_sampler_seconds=node_time-(a+b)/2,uncertainty_seconds=(b-a)/2))

    def stop_drivers(self):
        errors=[]
        if self.node_driver:
            path=self.node_driver
            probe=subprocess.run(['docker','exec',NODE,'test','-f',path+'.pid'],capture_output=True)
            if probe.returncode==0:
                try: self.node('/usr/local/bin/bpfgo-faultload','-stop',path)
                except Exception as e: errors.append(str(e))
            elif probe.returncode!=1: errors.append('cannot inspect node driver')
            if not errors: self.node_driver=None
        for name in self.driver_pods[:]:
            try:
                self.kube('delete','pod',name,'--ignore-not-found=true','--wait=true','--timeout=30s',timeout=35)
                self.kube('delete','configmap',name,'--ignore-not-found=true')
                self.driver_pods.remove(name)
            except Exception as e: errors.append(str(e))
        if errors: raise RuntimeError(str(errors))

    def case(self,rep,placement):
        plan=self.stage_plan
        name=f'repeat-{rep}-{placement}'
        self.output=self.base/name; self.output.mkdir()
        self.remote=self.remote_base+'/'+name
        self.configure(name)
        self.calibrate('clock.json')
        baseline=self.sample()
        if 'pending_diagnostics' not in baseline['ebpf']: raise RuntimeError('diagnostic collector is not active')
        driver_name='bpfgo-load-'+self.base.name.removeprefix('live-')+'-'+name
        if placement=='pod':
            self.driver_pods.append(driver_name)
            config=dict(apiVersion='v1',kind='ConfigMap',metadata=dict(name=driver_name,namespace='go-lab'),data={'targets.json':json.dumps(self.targets)})
            self.kube('create','-f','-',input=json.dumps(config))
            pod=driver_pod(driver_name,plan['driver_image'],plan)
            save(self.output/'driver-pod-manifest.json',pod)
            self.kube('create','-f','-',input=json.dumps(pod))
        else:
            self.node_driver=self.remote+'/requests.jsonl'
            command('docker','exec','-d',NODE,'/usr/local/bin/bpfgo-faultload',
                    *driver_args(plan,self.remote+f'/targets-{self.n}.json',self.node_driver))
        self.event('load_started',repeat=rep,placement=placement)
        start=time.monotonic(); deadline=start+plan['duration_seconds']+plan['start_delay_seconds']+45
        seq=0; monitor=Monitor(PLAN7['thresholds'])
        while True:
            if time.monotonic()>deadline: raise TimeoutError('driver did not finish')
            time.sleep(max(0,baseline['monotonic']+plan['sample_seconds']-time.monotonic()))
            current=self.sample(); seq+=1
            f=self.features(baseline,current,seq)
            prediction=monitor.step(f); prediction['emitted_utc']=now()
            for filename,value in [('features.jsonl',f),('monitor.jsonl',prediction)]:
                with (self.output/filename).open('a') as out: out.write(json.dumps(value)+'\n')
            self.event('sample',sequence=seq,reliable=f['reliable'],warning=prediction['warning'],
                       queue=current['ebpf'].get('pending_diagnostics',{}).get('depth'),health=current['ebpf'].get('health'))
            baseline=current
            if placement=='pod':
                state=json.loads(self.kube('get','pod',driver_name,'-o','json'))
                if state['status']['phase']=='Failed': raise RuntimeError('driver Pod failed')
                done=state['status']['phase']=='Succeeded'
                save(self.output/'driver-pod-state.json',state)
            else:
                probe=subprocess.run(['docker','exec',NODE,'test','-f',self.node_driver+'.pid'],capture_output=True)
                if probe.returncode not in (0,1): raise RuntimeError('cannot inspect driver status')
                done=probe.returncode==1 and time.monotonic()-start>plan['start_delay_seconds']
            if done: break
        requests=self.kube('logs',driver_name,'--tail=-1',timeout=60) if placement=='pod' else self.node('cat',self.node_driver,timeout=60)
        (self.output/'requests.jsonl').write_text(requests)
        self.calibrate('clock-end.json')
        save(self.output/'pods-after.json',json.loads(self.kube('get','pods','-l','app=api','-o','json')))
        (self.output/'api.log').write_text(self.kube('logs','-l','app=api','--tail=-1',f'--max-log-requests={self.n}',timeout=60))
        self.stop_drivers()
        self.completed.append(name); save(self.base/'completed.json',self.completed)
        self.event('case_completed',name=name)

    def run(self):
        self.prepare()
        jobs=[(rep,placement) for rep in range(self.stage_plan['repeats']) for placement in self.stage_plan['placements']]
        random.Random(self.stage_plan['seed']).shuffle(jobs)
        save(self.base/'order.json',jobs)
        paths=['experiments/stage9.py','experiments/overload.py','experiments/overload_live.py','experiments/live.py',
               'scripts/fault_experiment.py','cmd/faultload/main.go']
        paths += [p.relative_to(ROOT).as_posix() for p in (ROOT/'internal/kubemetrics').glob('*.go')]
        paths += [p.relative_to(ROOT).as_posix() for p in (ROOT/'internal/ebpf').rglob('*.[ch]')]
        for path in paths:
            target=self.base/'source'/path; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes((ROOT/path).read_bytes())
        save(self.base/'provenance.json',dict(plan_sha256=hashlib.sha256((self.base/'stage9-plan.json').read_bytes()).hexdigest(),
            driver_sha256=hashlib.sha256((ROOT/'bin/bpfgo-faultload').read_bytes()).hexdigest(),
            source_sha256={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths},
            images={name:command('docker','image','inspect',name,'--format','{{.Id}}').strip() for name in ['go-lab:stage7',self.stage_plan['driver_image'],self.stage_plan['monitor_image']]}))
        for rep,placement in jobs: self.case(rep,placement)

    def cleanup(self):
        errors=[]
        try: self.stop_drivers()
        except Exception as e: errors.append(str(e))
        self.output=self.base; self.remote=self.remote_base; self.load_path=None
        try: self.cleanup_live()
        except Exception as e: errors.append(str(e))
        if 'monitor' in self.original:
            try:
                self.template_patch('daemonset','bpfgo',self.original['monitor']); self.rollout('daemonset/bpfgo')
                actual=json.loads(self.kube('get','daemonset','bpfgo','-o','json'))['spec']['template']
                if actual!=self.original['monitor']: raise RuntimeError('monitor restoration mismatch')
            except Exception as e: errors.append(str(e))
        save(self.base/'cleanup.json',dict(ok=not errors,errors=errors))
        if errors: raise RuntimeError(str(errors))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',type=Path,default=ROOT/'experiments/stage9-plan.json')
    parser.add_argument('--restore-only',type=Path)
    args=parser.parse_args()
    if args.restore_only:
        directory=args.restore_only.resolve()
        if directory.parent!=(ROOT/'experiments/results').resolve() or not directory.name.startswith('live-') or not (directory/'stage9-plan.json').is_file():
            parser.error('expected local stage 9 results directory')
        run=TelemetryExperiment.__new__(TelemetryExperiment)
        run.base=run.output=directory; run.remote_base=run.remote='/run/bpfgo-faults/'+directory.name
        run.kubeconfig=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
        run.original=json.loads((directory/'original.json').read_text()); run.leases=[]; run.load_path=None
        run.started=time.monotonic(); run.node_driver=None
        prefix='bpfgo-load-'+directory.name.removeprefix('live-')+'-'
        resources=json.loads(run.kube('get','pods,configmaps','-o','json'))['items']
        run.driver_pods=sorted({p['metadata']['name'] for p in resources if p['metadata']['name'].startswith(prefix)})
        # Node loads are bounded at 60s plus delay/drain. Only stop PID-checked
        # paths from this run; a reboot may already have removed /run.
        probe=subprocess.run(['docker','exec',NODE,'test','-d',run.remote],capture_output=True)
        if probe.returncode==0:
            for pid in run.node('find',run.remote,'-maxdepth','2','-name','requests.jsonl.pid').splitlines():
                if not pid.startswith(run.remote+'/'): raise RuntimeError('unexpected runtime path')
                run.node_driver=pid[:-4]; run.stop_drivers()
        elif probe.returncode!=1 or probe.stderr: raise RuntimeError('cannot inspect runtime')
        run.cleanup()
    else:
        run=TelemetryExperiment(json.loads(args.plan.read_text()))
        def stop(*_): raise KeyboardInterrupt()
        signal.signal(signal.SIGTERM,stop)
        try: run.run()
        except BaseException as e: run.event('aborted',error=repr(e)); raise
        finally: run.cleanup()
        print('STAGE9_RESULT '+str(run.base),flush=True)
