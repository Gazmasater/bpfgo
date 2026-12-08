"""Isolated stage11 runner; imports but never edits frozen stage9/10 collectors."""
import argparse, copy, json, math, signal, subprocess, sys, time, shutil
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from stage10 import ResponseExperiment, append, digest
from stage9 import driver_pod
from overload_live import ROOT, NODE, command, save, now
from stage10_analysis import monotonic_origin
from stage10_features import measurement

DEFAULT=dict(stage=11,pods=30,max_open=4,max_idle=4,rate_per_pod=1,
    sample_seconds=1,start_delay_seconds=8,drain_seconds=4,workers_per_pod=64,
    monitor_image='bpfgo:stage9',api_image='go-lab:stage10',driver_image='bpfgo-faultload:stage11',
    lease_seconds=120,maximum_anchor_uncertainty_seconds=.1,baseline_windows=10)

class StabilityExperiment(ResponseExperiment):
    def __init__(self,plan):
        for job in plan['jobs']:
            if not 0<job['duration_seconds']<=1800 or not job['rates'] or any(not math.isfinite(r) or not .1<=r<=1000 for r in job['rates']):raise ValueError('invalid bounded load plan')
        super().__init__(dict(DEFAULT,**plan))
        save(self.base/'stage11-plan.json',self.stage_plan)
        self.model=None
        self.pg_container=None
        self.pg_pod_uid=None
        self.monitor_ip=None
        inherited=plan.get('inherited_duration_source')
        if inherited:
            source=(ROOT/inherited).resolve()
            if source.parent!=(ROOT/'experiments/results').resolve():raise ValueError('inherited source outside results')
            names=json.loads((source/'completed.json').read_text())
            expected=[j for j in self.stage_plan['jobs'] if j['split']=='duration_validation']
            if names!=[j['name'] for j in expected]:raise ValueError('only completed duration validation may be inherited')
            for job in expected:
                path=source/job['name']
                if json.loads((path/'assignment.json').read_text())!=job:raise ValueError('inherited assignment mismatch')
                for name,value in json.loads((path/'manifest.json').read_text()).items():
                    if digest(path/name)!=value:raise ValueError('inherited file mismatch')
                shutil.copytree(path,self.base/job['name'])
            self.completed=names;save(self.base/'completed.json',names)
            save(self.base/'inherited-duration.json',dict(source=inherited,runs=names,original_sha256=digest(source/'original.json'),
                manifest_sha256={name:digest(source/name/'manifest.json') for name in names},
                note='Exact copies of four completed duration runs, counted once; interruption occurred before any calibration or test run'))
    def prepare(self):
        command('docker','cp',str(ROOT/'bin/stage11/stage11control'),NODE+':/usr/local/bin/bpfgo-stage11-control')
        super().prepare()
        inherited=self.stage_plan.get('inherited_duration_source')
        if inherited and self.original!=json.loads((ROOT/inherited/'original.json').read_text()):raise RuntimeError('restored initial configuration differs from inherited duration runs')
        pg=json.loads(self.kube('get','statefulset','postgres','-o','json'))['spec']['template']
        pg['spec']['containers'][0]['args']+=['-c','max_connections=250']
        if self.stage_plan.get('pg_cpu_limit'):
            pg['spec']['containers'][0]['resources']['limits']['cpu']=self.stage_plan['pg_cpu_limit']
        self.template_patch('statefulset','postgres',pg);self.rollout('statefulset/postgres')
        self.experimental_pg=pg;save(self.base/'experimental-postgres-template.json',pg)
        state=json.loads(self.kube('get','pod','postgres-0','-o','json'))
        save(self.base/'postgres-start.json',state)
        self.pg_container=state['status']['containerStatuses'][0]['containerID'].split('://')[1]
        self.pg_pod_uid=state['metadata']['uid']
    def kube(self,*args,**kwargs):
        if self.stage_plan.get('direct_transport') and self.pg_container and args[:3]==('exec','postgres-0','--'):
            previous_id=self.pg_container
            try:return self.node('crictl','exec',previous_id,*args[3:],**kwargs)
            except Exception as original_error:
                # kubectl exec resolves the current container on each call. Preserve
                # that behavior after a container restart without hiding a Pod replacement.
                state=json.loads(super().kube('get','pod','postgres-0','-o','json'))
                if state['metadata']['uid']!=self.pg_pod_uid:raise RuntimeError('unexpected PostgreSQL Pod replacement during collection') from original_error
                statuses=state.get('status',{}).get('containerStatuses',[])
                current=next((s for s in statuses if s.get('name')=='postgres' and s.get('state',{}).get('running') and s.get('containerID')),None)
                if current is None:raise original_error
                current_id=current['containerID'].split('://')[1]
                if current_id==previous_id:raise original_error
                self.pg_container=current_id
                event=dict(t=time.monotonic(),pod_uid=self.pg_pod_uid,previous_container=previous_id,current_container=current_id,
                    restart_count=current['restartCount'],trigger=str(original_error),query_recovered=False)
                try:
                    result=self.node('crictl','exec',current_id,*args[3:],**kwargs)
                    event['query_recovered']=True
                    return result
                finally:append(self.output/'transport-container-refresh.jsonl',event)
        return super().kube(*args,**kwargs)
    def snapshot(self,kind):
        if self.stage_plan.get('direct_transport') and self.monitor_ip and kind=='pods':
            return self.node('curl','-fsS','--max-time','5',f'http://{self.monitor_ip}:9464/pods')
        return super().snapshot(kind)
    def rollout(self,resource,seconds=600):
        # Preparation/restoration only: controller recovery must not truncate a measurement.
        return super().rollout(resource,seconds)
    def control_plane_snapshot(self,phase):
        started=time.monotonic()
        try:
            value=json.loads(command('kubectl','--kubeconfig',self.kubeconfig,'-n','kube-system','get','pods','-o','json',timeout=30))
            save(self.output/('control-plane-'+phase+'.json'),dict(started=started,completed=time.monotonic(),pods=value))
        except Exception as e:
            save(self.output/('control-plane-'+phase+'.json'),dict(started=started,completed=time.monotonic(),error=repr(e)))
    def configure(self,name):
        self.monitor_ip=None
        if self.stage_plan.get('reset_postgres_each_case'):
            self.pg_container=None
            actual=json.loads(self.kube('get','statefulset','postgres','-o','json'))['spec']['template']
            if actual!=self.experimental_pg:raise RuntimeError('PostgreSQL template changed outside experiment')
            before=json.loads(self.kube('get','pod','postgres-0','-o','json'))
            save(self.output/'postgres-reset-before.json',before)
            self.kube('delete','pod','postgres-0','--wait=true','--timeout=60s',timeout=65)
            deadline=time.monotonic()+600
            while time.monotonic()<deadline:
                try:
                    value=self.kube('get','pod','postgres-0','--ignore-not-found','-o','json')
                    after=json.loads(value) if value.strip() else {}
                except Exception as e:
                    append(self.output/'postgres-reset-observations.jsonl',dict(t=time.monotonic(),error=repr(e)))
                    time.sleep(1);continue
                statuses=after.get('status',{}).get('containerStatuses',[])
                append(self.output/'postgres-reset-observations.jsonl',dict(t=time.monotonic(),uid=after.get('metadata',{}).get('uid'),status=after.get('status')))
                if after.get('metadata',{}).get('uid') not in (None,before['metadata']['uid']) and statuses and all(s.get('ready') and s.get('containerID') for s in statuses):break
                time.sleep(1)
            else:raise RuntimeError('new PostgreSQL Pod did not become ready after reset')
            self.rollout('statefulset/postgres')
            save(self.output/'postgres-reset-after.json',after)
        super().configure(name)
        state=json.loads(super().kube('get','pod','postgres-0','-o','json'))
        self.pg_container=state['status']['containerStatuses'][0]['containerID'].split('://')[1]
        self.pg_pod_uid=state['metadata']['uid']
        if self.stage_plan.get('direct_transport'):
            pods=json.loads(self.kube('get','pods','-l','app=bpfgo','-o','json'))['items']
            pod=next(p for p in pods if not p['metadata'].get('deletionTimestamp'))
            self.monitor_ip=pod['status']['podIP']
            save(self.output/'monitor-before.json',pod)
            if not (self.base/'transport-check.json').exists():
                sql=(ROOT/'experiments/stage10-snapshot.sql').read_text()
                via_api=json.loads(super().kube('exec','postgres-0','--','psql','-U','lab','-d','lab','-At','-c',sql))
                direct=json.loads(self.kube('exec','postgres-0','--','psql','-U','lab','-d','lab','-At','-c',sql))
                api_ebpf=json.loads(super().snapshot('pods'));direct_ebpf=json.loads(self.snapshot('pods'))
                ok=via_api['server']==direct['server'] and set(api_ebpf)==set(direct_ebpf)
                save(self.base/'transport-check.json',dict(ok=ok,pg_api=via_api,pg_direct=direct,ebpf_api=api_ebpf,ebpf_direct=direct_ebpf))
                if not ok:raise RuntimeError('transport equivalence check failed')
        if self.stage_plan.get('prewarm_all_connections'):
            start=time.monotonic();ack=self.control(pool=1)
            snapshots=[]
            from overload_live import metrics
            while time.monotonic()-start<45:
                time.sleep(1)
                raw=json.loads(self.node('/usr/local/bin/bpfgo-metricsprobe',self.remote+f'/targets-{self.n}.json'))
                states=[metrics(a['metrics']) for a in raw if not a.get('error')]
                counts=[m.get('api_db_open_connections') for m in states]
                snapshots.append(dict(t=time.monotonic(),open=counts))
                if len(counts)==self.n and all(n==self.stage_plan['max_open'] for n in counts):break
            else:raise RuntimeError('unable to prewarm all pool connections')
            removal=self.control();time.sleep(3)
            save(self.output/'pool-prewarm.json',dict(started=start,completed=time.monotonic(),ack=ack,removal=removal,snapshots=snapshots))
    def cleanup(self):
        self.pg_container=None;self.monitor_ip=None
        # A saturated DB can be in CrashLoopBackOff; API readiness depends on it.
        # Restore the dependency before the inherited API rollout wait.
        self.stop_drivers()
        for lease in self.leases[:]:self.restore_leases([lease],verify_traffic=False)
        if 'postgres' in self.original:
            self.template_patch('statefulset','postgres',self.original['postgres']);self.rollout('statefulset/postgres')
            save(self.base/'postgres-first-restoration.json',dict(ok=True,t=time.monotonic()))
        super().cleanup()
    def configure_case(self,idle):
        super().configure_case(idle)
    def collect(self,seconds):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            time.sleep(max(0,self.previous['monotonic']+self.stage_plan['sample_seconds']-time.monotonic()))
            current=self.sample();self.sequence+=1;server=self.server_sample()
            old=self.features(self.previous,current,self.sequence)
            f=measurement(self.previous,current,old,(self.previous_server,server))
            before=sum(v.get('api_active_requests',0) for v in self.previous['apps_parsed'].values())
            active=sum(v.get('api_active_requests',0) for v in current['apps_parsed'].values())
            f.update(active_requests=active,arrival_rps=max(0,(f['requests']+active-before)/f['seconds']))
            def app_counters_ok(keys):
                if not 0<f['seconds']<=3*self.stage_plan['sample_seconds']:return False
                if len(current['apps_parsed'])!=self.n or len(self.previous['apps_parsed'])!=self.n:return False
                for target in self.targets:
                    a=self.previous['apps_parsed'].get(target['pod_uid'],{});b=current['apps_parsed'].get(target['pod_uid'],{})
                    for key in keys:
                        if key not in a or key not in b or not math.isfinite(b[key]) or b[key]<a[key]:return False
                return True
            f['app_reliable']=app_counters_ok(('api_requests_total','api_errors_total','api_observed_seconds_count','api_observed_seconds_sum')) and f['values']['api_p95_ms'] is not None
            f['queue_reliable']=f['app_reliable'] and app_counters_ok(('api_db_query_roundtrip_seconds_count','api_db_query_roundtrip_seconds_sum')) and f['values']['roundtrip_ms'] is not None
            append(self.output/'stage9-features.jsonl',old);append(self.output/'measurements.jsonl',f)
            if self.monitor is not None:
                prediction=self.monitor.step(f);prediction.update(emitted_t=time.monotonic(),emitted_utc=now())
                append(self.output/'predictions.jsonl',prediction)
            self.previous=current;self.previous_server=server
    def change_tcp(self,leases,ms):
        if not 0<=ms<=300:raise ValueError('TCP delay out of bounds')
        return json.loads(command('docker','exec','-i',NODE,'/usr/local/bin/bpfgo-stage11-control',input=json.dumps(dict(
            Mode='tcp',Prefix=self.remote,Destination=self.postgres+':5432',Leases=leases,Delay=ms,TTL=120))))
    def control(self,pool=0,sql=0):
        return json.loads(command('docker','exec','-i',NODE,'/usr/local/bin/bpfgo-stage11-control',input=json.dumps(dict(
            Mode='control',Prefix=self.remote,Targets=self.targets,Pool=pool,SQL=sql,TTL=120))))
    def archived(self,filename):
        remote=self.remote+'/archive/wrapped.jsonl'
        with (self.output/filename).open('wb') as out:
            subprocess.run(['docker','exec',NODE,'cat',remote],stdout=out,stderr=subprocess.PIPE,check=True,timeout=60)
    def stop_drivers(self):
        if self.driver_pods and not (self.output/'wrapped-requests.jsonl').exists():
            try:self.archived('wrapped-requests.partial.jsonl')
            except Exception as e:self.event('partial_archive_unavailable',error=str(e))
        super().stop_drivers()
    def finish_case(self,driver):
        self.kube('wait','--for=jsonpath={.status.phase}=Succeeded','pod/'+driver,'--timeout=30s',timeout=35)
        self.archived('wrapped-requests.jsonl')
        with (self.output/'requests.jsonl').open('w') as out:
            for line in (self.output/'wrapped-requests.jsonl').open():
                r=json.loads(line)
                if r['kind']=='request':out.write(r['line']+'\n')
        save(self.output/'driver-pod-state.json',json.loads(self.kube('get','pod',driver,'-o','json')))
        save(self.output/'pods-after.json',json.loads(self.kube('get','pods','-l','app=api','-o','json')))
        save(self.output/'postgres-after.json',json.loads(self.kube('get','pod','postgres-0','-o','json')))
        save(self.output/'monitor-after.json',json.loads(self.kube('get','pods','-l','app=bpfgo','-o','json')))
        self.control_plane_snapshot('after')
        self.stop_drivers()
        save(self.output/'manifest.json',{f.name:digest(f) for f in self.output.iterdir() if f.is_file()})
        self.completed.append(self.output.name);save(self.base/'completed.json',self.completed)
        self.event('case_completed',name=self.output.name,completed=len(self.completed))
    def case11(self,job):
        p=self.stage_plan;name=job['name']
        self.output=self.base/name;self.output.mkdir();self.remote=self.remote_base+'/'+name
        save(self.output/'assignment.json',job)
        self.configure(name)
        self.control_plane_snapshot('before')
        save(self.output/'postgres-before.json',json.loads(self.kube('get','pod','postgres-0','-o','json')))
        if job.get('actions'):
            sandboxes=json.loads(self.node('crictl','pods','--namespace','go-lab','--name','api','-o','json'))['items']
            for target in self.targets:
                s=next(s for s in sandboxes if s['metadata']['uid']==target['pod_uid'] and s['state']=='SANDBOX_READY')
                target['sandbox_pid']=json.loads(self.node('crictl','inspectp',s['id']))['info']['pid']
        save(self.output/'targets.json',self.targets)
        self.node('mkdir','-p',self.remote+'/archive');self.node('chown','65532:65532',self.remote+'/archive')
        driver='bpfgo-load-'+self.base.name.removeprefix('live-')+'-'+name
        self.driver_pods.append(driver)
        self.kube('create','-f','-',input=json.dumps(dict(apiVersion='v1',kind='ConfigMap',metadata=dict(name=driver,namespace='go-lab'),data={'targets.json':json.dumps(self.targets)})))
        load=dict(p,duration_seconds=job['duration_seconds'],rate_per_pod=job['rates'][0])
        manifest=driver_pod(driver,p['driver_image'],load)
        c=manifest['spec']['containers'][0]
        c['args']+=['-rates',','.join(map(str,job['rates'])),'-step',str(job['step_seconds'])+'s']
        c['env']=[dict(name='STAGE11_ARCHIVE',value='/archive/wrapped.jsonl')]
        c['volumeMounts'].append(dict(name='archive',mountPath='/archive'))
        c['resources']['limits']['memory']='512Mi'
        manifest['spec']['volumes'].append(dict(name='archive',hostPath=dict(path=self.remote+'/archive',type='Directory')))
        save(self.output/'driver-pod-manifest.json',manifest)
        self.kube('create','-f','-',input=json.dumps(manifest))
        self.kube('wait','--for=condition=Ready','pod/'+driver,'--timeout=600s',timeout=605)
        time.sleep(p['start_delay_seconds']+2)
        self.previous=self.sample();self.previous_server=self.server_sample();self.sequence=0
        self.monitor=None
        if self.model:
            from stage11_model import Forecast
            self.monitor=Forecast(self.model)
        self.collect(5)
        self.archived('early-wrapper.jsonl')
        early=[json.loads(line) for line in (self.output/'early-wrapper.jsonl').read_text().splitlines()]
        anchor=monotonic_origin(early);save(self.output/'clock-anchor-baseline.json',anchor)
        if anchor['uncertainty']>p['maximum_anchor_uncertainty_seconds']:raise RuntimeError('clock uncertainty')
        origin=anchor['origin'];actions=iter(job.get('actions',[]));action=next(actions,None);leases=[]
        while time.monotonic()<origin+job['duration_seconds']:
            elapsed=time.monotonic()-origin
            if action and elapsed>=action['at']:
                started=time.monotonic()
                if leases and not action.get('tcp_ms'):
                    with ThreadPoolExecutor(max_workers=8) as ex:list(ex.map(lambda lease:self.restore_leases([lease]),leases))
                    leases=[]
                ack=[]
                if not action.get('tcp_ms'):ack=self.control(sql=action.get('sql_ms',0),pool=action.get('pool_ms',0))
                if action.get('tcp_ms'):
                    if leases:ack=self.change_tcp(leases,action['tcp_ms'])
                    else:
                        def inj(t):return self.inject([t],'delay','action-'+str(action['at']),action['tcp_ms'],180)[0]
                        with ThreadPoolExecutor(max_workers=8) as ex:leases=list(ex.map(inj,self.targets))
                append(self.output/'interventions.jsonl',dict(action=action,started=started,completed=time.monotonic(),ack=ack,leases=leases))
                action=next(actions,None)
            self.collect(.01)
        if leases:
            with ThreadPoolExecutor(max_workers=8) as ex:list(ex.map(lambda lease:self.restore_leases([lease]),leases))
        if job.get('actions'):
            started=time.monotonic();ack=self.control()
            append(self.output/'interventions.jsonl',dict(action={'at':'final_cleanup'},started=started,completed=time.monotonic(),ack=ack,leases=[]))
        self.finish_case(driver)
    def run11(self):
        source={}
        for folder in ('experiments','cmd/stage11load','cmd/stage11clock','cmd/stage11control'):
            for f in (ROOT/folder).glob('*'):
                if f.is_file() and (f.name.startswith('stage11') or folder.startswith('cmd')):
                    rel=f.relative_to(ROOT);dest=self.base/'source'/rel;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(f.read_bytes());source[str(rel)]=digest(f)
        save(self.base/'provenance.json',dict(source=source,plan_sha256=digest(self.base/'stage11-plan.json'),
            stage9_driver_sha256=digest(ROOT/'bin/bpfgo-faultload'),stage11_driver_sha256=digest(ROOT/'bin/stage11/stage11load'),
            stage11_control_sha256=digest(ROOT/'bin/stage11/stage11control'),
            images={v:command('docker','image','inspect',v,'--format','{{.Id}}').strip() for v in (self.stage_plan['api_image'],self.stage_plan['monitor_image'],self.stage_plan['driver_image'])}))
        imported=['stage9.py','stage10.py','stage10_features.py','stage10_analysis.py','overload_live.py','live.py','overload.py']
        for name in imported:
            f=ROOT/'experiments'/name;dest=self.base/'source/experiments'/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(f.read_bytes())
        for name in ('stage11.md','stage11-run-notes.md'):
            f=ROOT/'docs'/name;dest=self.base/'source/docs'/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(f.read_bytes())
        provenance=json.loads((self.base/'provenance.json').read_text())
        provenance['archived_source_sha256']={f.relative_to(self.base/'source').as_posix():digest(f) for f in (self.base/'source').rglob('*') if f.is_file()}
        save(self.base/'provenance.json',provenance)
        self.prepare()
        for job in self.stage_plan['jobs']:
            if job['name'] in self.completed:continue
            if self.stage_plan.get('forecast') and job['split']=='test' and self.model is None:
                from stage11_response import calibrate
                capacity_file=ROOT/self.stage_plan['capacity_file']
                capacity=json.loads(capacity_file.read_text())
                for name in ('stage11.py','stage11_model.py','stage11_response.py','stage11_eval.py','stage11_data.py'):
                    if digest(ROOT/'experiments'/name)!=digest(self.base/'source/experiments'/name):raise RuntimeError('source changed during calibration: '+name)
                self.model=calibrate(self.base,capacity);save(self.base/'frozen-model.json',self.model)
                save(self.base/'model-freeze.json',dict(t=time.monotonic(),utc=now(),sha256=digest(self.base/'frozen-model.json'),
                    capacity_sha256=digest(capacity_file),completed=self.completed[:],sources={name:digest(ROOT/'experiments'/name) for name in ('stage11.py','stage11_model.py','stage11_response.py','stage11_eval.py','stage11_data.py')}))
                self.event('model_frozen',response_available=self.model['response_available'])
            self.case11(job)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--plan',type=Path,required=True);args=parser.parse_args()
    run=StabilityExperiment(json.loads(args.plan.read_text()))
    signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(KeyboardInterrupt()))
    try:run.run11()
    except BaseException as e:run.event('aborted',error=repr(e));raise
    finally:run.cleanup()
    print('STAGE11_RESULT '+str(run.base),flush=True)
