#!/usr/bin/env python3
"""Collect real 10/30/100 Pod fault windows, then compare identical inputs.

Temporary API, PostgreSQL and CoreDNS settings are saved and restored in finally.
Only Pod->PostgreSQL traffic is faulted using the existing leased faultguard.
"""
import copy
import argparse
import datetime as dt
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from fault_experiment import Experiment,command,save,NODE
from compare import PLAN,graph,run_dataset


class Live(Experiment):
    def __init__(self):
        self.kubeconfig=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
        self.run_id=dt.datetime.now(dt.timezone.utc).strftime('live-%Y%m%d-%H%M%S')
        self.output=ROOT/'experiments/results'/self.run_id;self.output.mkdir(parents=True)
        self.remote='/run/bpfgo-faults/'+self.run_id
        self.started=time.monotonic();self.leases=[];self.plan=dict(delay_ms=PLAN['delay_ms'],lease_seconds=180)
        self.original={};self.load_path=None;self.datasets=[]
        save(self.output/'plan.json',PLAN);self.event('start',directory=str(self.output))

    def template_patch(self,kind,name,template):
        self.kube('patch',kind,name,'--type=json','-p',json.dumps([dict(op='replace',path='/spec/template',value=template)]))

    def rollout(self,resource,seconds=240):
        self.kube('rollout','status',resource,f'--timeout={seconds}s',timeout=seconds+10)

    def prepare(self):
        self.original['api']=json.loads(self.kube('get','deployment','api','-o','json'))['spec']
        self.original['postgres']=json.loads(self.kube('get','statefulset','postgres','-o','json'))['spec']['template']
        self.original['dns_replicas']=json.loads(command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','get','deployment','coredns','-o','json'))['spec']['replicas']
        save(self.output/'original.json',self.original)
        template=copy.deepcopy(self.original['postgres'])
        c=template['spec']['containers'][0]
        c['args']=['-c','shared_buffers=128MB','-c','max_connections=250']
        self.template_patch('statefulset','postgres',template);self.rollout('statefulset/postgres')
        template=copy.deepcopy(self.original['api']['template'])
        c=next(x for x in template['spec']['containers'] if x['name']=='api')
        c['image']='go-lab:stage4'
        c['env']=[x for x in c['env'] if x['name'] not in ('DB_MAX_OPEN_CONNS','DB_MAX_IDLE_CONNS')]
        c['env']+=[dict(name='DB_MAX_OPEN_CONNS',value='4'),dict(name='DB_MAX_IDLE_CONNS',value='0')]
        c['resources']['requests']=dict(cpu='10m',memory='16Mi')
        self.template_patch('deployment','api',template);self.rollout('deployment/api')
        self.postgres=json.loads(self.kube('get','service','postgres','-o','json'))['spec']['clusterIP']
        self.node('mkdir','-p',self.remote)
        for name in ('faultguard','faultload'):
            command('docker','cp',ROOT/'bin'/('bpfgo-'+name),f'{NODE}:/usr/local/bin/bpfgo-{name}')
            self.node('chmod','755','/usr/local/bin/bpfgo-'+name)

    def stop_load(self):
        if self.load_path:
            self.node('/usr/local/bin/bpfgo-faultload','-stop',self.load_path)
            time.sleep(3)
            (self.output/Path(self.load_path).name).write_text(self.node('cat',self.load_path))
            self.load_path=None

    def scale(self,n):
        self.event('scale_started',pods=n)
        if n==100:
            # Node maxPods=110; one CoreDNS replica leaves exactly 100 API slots.
            command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','scale','deployment/coredns','--replicas=1')
        self.kube('scale','deployment/api',f'--replicas={n}');self.rollout('deployment/api',300)
        pods=[p for p in json.loads(self.kube('get','pods','-l','app=api','-o','json'))['items'] if not p['metadata'].get('deletionTimestamp')]
        if len(pods)!=n or any(p['status']['phase']!='Running' for p in pods):raise RuntimeError('unstable Pod inventory')
        save(self.output/f'kubernetes-{n}.json',pods)
        sandboxes=json.loads(self.node('crictl','pods','--namespace','go-lab','--name','api','-o','json'))['items']
        self.targets=[]
        nodeuid=json.loads(self.kube('get','node',NODE,'-o','json'))['metadata']['uid']
        identities=[]
        for p in sorted(pods,key=lambda p:p['metadata']['uid']):
            uid=p['metadata']['uid'];sandbox=next(s for s in sandboxes if s['metadata']['uid']==uid and s['state']=='SANDBOX_READY')
            pid=json.loads(self.node('crictl','inspectp',sandbox['id']))['info']['pid']
            self.targets.append(dict(pod=p['metadata']['name'],pod_uid=uid,ip=p['status']['podIP'],sandbox_pid=pid,url=f"http://{p['status']['podIP']}:8080/api/items/1"))
            color='/'.join(['go-lab',nodeuid,p['metadata']['labels']['pod-template-hash'],p['status']['containerStatuses'][0]['imageID']])
            identities.append(dict(uid=uid,name=p['metadata']['name'],color=color,service=self.postgres+':5432'))
        self.dataset=dict(source='live-kind-stage5',graph=graph(identities),min_samples=PLAN['live_min_samples'],frames=[])
        self.n=n;self.seq=0
        target_path=f'{self.remote}/targets-{n}.json'
        command('docker','exec','-i',NODE,'tee',target_path,input=json.dumps(self.targets))
        self.load_path=f'{self.remote}/requests-{n}.jsonl'
        command('docker','exec','-d',NODE,'/usr/local/bin/bpfgo-faultload','-targets',target_path,'-output',self.load_path,'-rps',PLAN['live_rps_per_pod'],'-duration','10m')
        time.sleep(5)
        self.previous,self.previous_time=self.capture()
        self.event('scale_ready',pods=n)

    def capture(self):
        data=json.loads(self.snapshot('pods'));now=time.monotonic()
        with (self.output/f'raw-pods-{self.n}.jsonl').open('a') as f:f.write(json.dumps(data)+'\n')
        by_uid={p['pod_uid']:p for p in data['pods']}
        counts=[]
        for target in self.targets:
            pod=by_uid.get(target['pod_uid'])
            if not pod:raise RuntimeError('Pod telemetry identity disappeared')
            series=[s for s in pod['services'] if s['service']['name']=='postgres' and s['service']['namespace']=='go-lab']
            c=dict(attempts=0,established=0,errors=0,duration_sum_seconds=0.)
            for s in series:
                for key,source in [('attempts','connect_attempts'),('established','connect_established'),('errors','connect_errors'),('duration_sum_seconds','connect_duration_sum_seconds')]:c[key]+=s[source]
            counts.append(c)
        loss=sum(v for k,v in data['health'].items() if k!='unattributed_events')
        return dict(counts=counts,loss=loss),now

    def collect_live(self,phase,trial,count,affected=(),fault_start=0,leases=()):
        for offset in range(1,count+1):
            due=self.previous_time+PLAN['live_window_seconds']
            time.sleep(max(0,due-time.monotonic()))
            current,now=self.capture();reliable=current['loss']==self.previous['loss'];delta=[]
            for old,new in zip(self.previous['counts'],current['counts']):
                d={key:new[key]-old[key] for key in old}
                if any(v<0 for v in d.values()):raise RuntimeError('counter reset during experiment')
                delta.append(d)
            for path in leases:
                if self.lease_state(path)['phase']!='applied':raise RuntimeError('fault expired before measurement')
            self.seq+=1
            scored=offset in (PLAN['live_fault_score_offsets'] if phase=='fault' else PLAN['live_recovery_score_offsets'])
            frame=dict(window=dict(sequence=self.seq,seconds=now-self.previous_time,reliable=reliable,counts=delta),phase=phase,trial=trial,scored=scored,affected=list(affected),common=len(affected)==self.n,elapsed=now-self.started,fault_start=fault_start)
            self.dataset['frames'].append(frame);self.previous,self.previous_time=current,now
            save(self.output/f'live-{self.n}.json',self.dataset)
            self.event('window',pods=self.n,phase=phase,trial=trial,offset=offset,scored=scored,reliable=reliable)

    def run(self):
        self.prepare()
        for n in (10,30,100):
            self.scale(n)
            self.collect_live('normal','initial',PLAN['live_normal_windows'])
            for scenario in ('delay_one','errors_one','all_delay'):
                selected=self.targets if scenario=='all_delay' else self.targets[:1]
                name=f'{n}-{scenario}'
                leases=self.inject(selected,'loss' if scenario=='errors_one' else 'delay',name)
                start=self.event('fault_applied',pods=n,trial=name,targets=[p['pod_uid'] for p in selected])['elapsed']
                affected=list(range(n)) if scenario=='all_delay' else [0]
                self.collect_live('fault',name,PLAN['live_fault_windows'],affected,start,leases)
                self.restore_leases(leases)
                self.event('fault_restored',pods=n,trial=name)
                self.collect_live('recovery',name,PLAN['live_recovery_windows'])
            self.stop_load();self.datasets.append(self.output/f'live-{n}.json')
            save(self.output/'completed-scales.json',[p.stem for p in self.datasets])

    def cleanup_live(self):
        errors=[]
        for path in self.leases[:]:
            try:self.restore_leases([path],verify_traffic=False)
            except Exception as e:errors.append(str(e))
        try:self.stop_load()
        except Exception as e:errors.append(str(e))
        if self.original:
            try:
                self.kube('scale','deployment/api',f"--replicas={self.original['api']['replicas']}")
                self.rollout('deployment/api')
                self.template_patch('deployment','api',self.original['api']['template']);self.rollout('deployment/api')
                self.template_patch('statefulset','postgres',self.original['postgres']);self.rollout('statefulset/postgres')
                command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','scale','deployment/coredns',f"--replicas={self.original['dns_replicas']}")
                command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','rollout','status','deployment/coredns','--timeout=120s',timeout=130)
                actual=json.loads(self.kube('get','deployment','api','-o','json'))['spec']
                pg=json.loads(self.kube('get','statefulset','postgres','-o','json'))['spec']['template']
                if actual['template']!=self.original['api']['template'] or actual['replicas']!=self.original['api']['replicas'] or pg!=self.original['postgres']:raise RuntimeError('restoration mismatch')
                save(self.output/'restored-pods.json',json.loads(self.kube('get','pods','-o','json')))
            except Exception as e:errors.append(str(e))
        save(self.output/'cleanup.json',dict(ok=not errors,errors=errors));self.event('cleanup',errors=errors)
        if errors:raise RuntimeError(str(errors))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore-only',type=Path,help='restore a saved live run after interruption')
    args=parser.parse_args()
    if args.restore_only:
        directory=args.restore_only.resolve()
        if directory.parent!=(ROOT/'experiments/results').resolve() or not directory.name.startswith('live-'):
            parser.error('expected this repository experiments/results/live-* directory')
        run=Live.__new__(Live);run.kubeconfig=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
        run.output=directory;run.run_id=directory.name;run.remote='/run/bpfgo-faults/'+directory.name
        run.started=time.monotonic();run.original=json.loads((directory/'original.json').read_text());run.leases=[];run.load_path=None
        for path in run.node('find',run.remote,'-maxdepth','1','-type','f','-name','*.json').splitlines():
            state=json.loads(run.node('cat',path))
            if isinstance(state,dict) and 'guard_pid' in state and not state.get('restored'):run.leases.append(path)
        drivers=run.node('find',run.remote,'-maxdepth','1','-type','f','-name','requests-*.jsonl.pid').splitlines()
        if len(drivers)>1:raise RuntimeError('multiple drivers: inspect saved run before restoring')
        if drivers:run.load_path=drivers[0][:-4]
        run.cleanup_live();sys.exit(0)
    run=Live()
    def interrupt(*_):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt)
    try:run.run()
    except BaseException as e:run.event('aborted',error=repr(e));raise
    finally:run.cleanup_live()
    # CPU measurements run after the live workload, avoiding benchmark-induced faults.
    for path in run.datasets:run_dataset(path,run.output)
    print('RESULT '+str(run.output),flush=True)
