"""Stage 12 isolated causal experiments. No forecasting code is imported."""
import argparse,copy,datetime,hashlib,json,os,signal,subprocess,sys,time,traceback,threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
RUN_SOURCE=Path(__file__).read_bytes()
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()
NODE='go-lab-control-plane';NS='bpfgo-stage12';IMAGE='go-lab:stage12';PGIMAGE='postgres:17.7-alpine'
CONFIG=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def save(p,x):p.write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n')
def append(p,x):
    with p.open('a') as f:f.write(json.dumps(x)+'\n')
def cmd(*args,input=None,timeout=60,check=True):
    r=subprocess.run(list(map(str,args)),input=input,text=True,capture_output=True,timeout=timeout)
    if check and r.returncode:raise RuntimeError(f'{args[:5]}: {r.returncode}: {r.stderr[-1800:]} {r.stdout[-300:]}')
    return r.stdout
def kube(*args,**kw):return cmd('kubectl','--kubeconfig',CONFIG,'-n',NS,*args,**kw)
def apply(x):return kube('create','-f','-',input=json.dumps(x))
def pgsql(sql):return kube('exec','-i','postgres','--','psql','-v','ON_ERROR_STOP=1','-U','stage12','-d','lab','-At',input=sql)
def ensure_namespace():
    value=kube('get','namespace',NS,'--ignore-not-found','-o','json')
    if value.strip():assert json.loads(value)['metadata']['labels']['stage12-owner']==BASE.name
    else:apply(dict(apiVersion='v1',kind='Namespace',metadata=dict(name=NS,labels={'stage12-owner':BASE.name})))
def init_sql():
    return "CREATE TABLE items(id integer PRIMARY KEY,name text NOT NULL,value integer NOT NULL); INSERT INTO items VALUES(1,'baseline',42); CREATE EXTENSION pg_stat_statements;\n"+(ROOT/'experiments/stage10-server.sql').read_text()
class Case:
    def __init__(self,job):
        self.job=job;self.path=BASE/job['name'];self.path.mkdir();self.prefix='s12-'+BASE.name[-6:]+'-'+job['name'];self.helpers=[];self.children=[];self.files=[];self.created=[]
        save(self.path/'assignment.json',job);self.event('prepare')
        (self.path/'runner-source.py').write_bytes(RUN_SOURCE)
        (self.path/'environments-source.py').write_bytes((ROOT/'experiments/stage12_environments.py').read_bytes())
        save(self.path/'build.json',json.loads((BASE/'build.json').read_text()))
        self.legacy_stop=threading.Event();self.legacy_thread=None
    def event(self,event,**kw):
        append(self.path/'events.jsonl',dict(event=event,utc=now(),t=time.monotonic(),**kw))
    def helper(self,role,program,args,config,stdout,root=False,duration=None):
        name=self.prefix+'-'+role
        flags=['--network','container:'+NODE,'--cpus','1','--memory','512m']
        if self.job.get('helper_log_driver') is not None:
            assert self.job['helper_log_driver']=='none','Only the declared no-duplicate-log control is allowed'
            flags+=['--log-driver','none']
        if root:flags+=['--user','0:0','--pid','host','--cgroupns','host','--cap-add','SYS_PTRACE','--security-opt','apparmor=unconfined']
        cmd('docker','create','--name',name,'--label','stage12-owner='+BASE.name,*flags,'--entrypoint',program,IMAGE,*args)
        self.helpers.append(name)
        src=self.path/(role+'-config.json');save(src,config);cmd('docker','cp',src,name+':/config.json')
        out=(self.path/stdout).open('wb');err=(self.path/(role+'.stderr')).open('wb');self.files += [out,err]
        p=subprocess.Popen(['docker','start','-a',name],stdout=out,stderr=err);self.children.append(p)
        self.event('helper_started',role=role,name=name,pid=p.pid)
        return p,name
    def load(self,role,rates,duration,step=None):
        args=['-targets','/config.json','-output','-','-rps',str(rates[0]),'-rates',','.join(map(str,rates)),
              '-duration',str(duration)+'s','-step',str(step or duration)+'s','-workers','64','-drain','4s']
        return self.helper(role,'/clock',args,self.targets,role+'-wrapped.jsonl')
    def configure(self):
        job=self.job;ensure_namespace()
        probe=dict(exec=dict(command=['pg_isready','-U','stage12','-d','lab']),periodSeconds=10)
        pg=dict(name='postgres',image=PGIMAGE,imagePullPolicy='Never',
            args=['-c','shared_buffers=128MB','-c','max_connections=250','-c','shared_preload_libraries=pg_stat_statements','-c','pg_stat_statements.track=top','-c','log_connections=on','-c','log_disconnections=on','-c','track_io_timing=on'],
            env=[dict(name=k,value=v) for k,v in dict(POSTGRES_USER='stage12',POSTGRES_PASSWORD='stage12-local-lab',POSTGRES_DB='lab',PGDATA='/var/lib/postgresql/data/pgdata').items()],
            resources=dict(requests=dict(cpu='200m',memory='256Mi'),limits=dict(cpu=str(job.get('pg_cpu',.25)),memory='1Gi')),
            startupProbe=dict(exec=probe['exec'],periodSeconds=2,failureThreshold=60),readinessProbe=dict(exec=probe['exec'],periodSeconds=5),
            volumeMounts=[dict(name='data',mountPath='/var/lib/postgresql/data')])
        if job.get('liveness',True):pg['livenessProbe']=probe
        pgpod=dict(apiVersion='v1',kind='Pod',metadata=dict(name='postgres',namespace=NS,labels={'app':'stage12-pg','stage12-owner':BASE.name}),spec=dict(automountServiceAccountToken=False,containers=[pg],volumes=[dict(name='data',emptyDir={})]))
        save(self.path/'postgres-manifest.json',pgpod);apply(pgpod);self.created.append(('pod','postgres'))
        kube('wait','--for=condition=Ready','pod/postgres','--timeout=300s',timeout=310)
        # Confirm final TCP server, not the initialization server which accepts Unix sockets only.
        for attempt in range(60):
            try:pgsql('SELECT 1');break
            except Exception:time.sleep(1)
        pgsql(init_sql())
        service=dict(apiVersion='v1',kind='Service',metadata=dict(name='postgres',namespace=NS,labels={'stage12-owner':BASE.name}),spec=dict(selector={'app':'stage12-pg'},ports=[dict(port=5432,targetPort=5432)]))
        apply(service);self.created.append(('service','postgres'))
        self.pg=json.loads(kube('get','pod','postgres','-o','json'));self.pgip=self.pg['status']['podIP'];save(self.path/'postgres-before.json',self.pg)
        env=dict(DATABASE_URL=f'postgres://stage12:stage12-local-lab@postgres.{NS}.svc.cluster.local:5432/lab?sslmode=disable',GOMEMLIMIT='96MiB',DB_MAX_OPEN_CONNS='4',DB_MAX_IDLE_CONNS='4',LAB_EXPERIMENT_STAGE10='1',LAB_STAGE12_DIAGNOSTICS='1')
        if 'lifetime' in job:env['LAB_STAGE12_LIFETIME']=job['lifetime']
        api=dict(name='api',image=IMAGE,imagePullPolicy='Never',env=[dict(name=k,value=v) for k,v in env.items()]+[dict(name='POD_NAME',valueFrom=dict(fieldRef=dict(fieldPath='metadata.name')))],
            resources=dict(requests=dict(cpu='50m',memory='64Mi'),limits=dict(cpu='500m',memory='128Mi')),
            startupProbe=dict(httpGet=dict(path='/readyz',port=8080),periodSeconds=2,failureThreshold=60),
            readinessProbe=dict(httpGet=dict(path='/readyz',port=8080),periodSeconds=5),livenessProbe=dict(httpGet=dict(path='/livez',port=8080),periodSeconds=10))
        dep=dict(apiVersion='apps/v1',kind='Deployment',metadata=dict(name='api',namespace=NS,labels={'stage12-owner':BASE.name}),spec=dict(replicas=job['pods'],selector=dict(matchLabels={'app':'stage12-api'}),template=dict(metadata=dict(labels={'app':'stage12-api'}),spec=dict(automountServiceAccountToken=False,securityContext=dict(runAsUser=65532,runAsGroup=65532,runAsNonRoot=True),containers=[api]))))
        save(self.path/'api-manifest.json',dep);apply(dep);self.created.append(('deployment','api'))
        kube('rollout','status','deployment/api','--timeout=300s',timeout=310)
        self.apis=json.loads(kube('get','pods','-l','app=stage12-api','-o','json'))['items'];assert len(self.apis)==job['pods']
        save(self.path/'api-before.json',self.apis)
        self.targets=[dict(pod=p['metadata']['name'],pod_uid=p['metadata']['uid'],ip=p['status']['podIP'],url='http://'+p['status']['podIP']+':8080/api/items/1') for p in self.apis]
        self.probe_targets=[dict(name=p['metadata']['name'],url='http://'+p['status']['podIP']+':8080',match='pod'+p['metadata']['uid'].replace('-','_'),role='api') for p in self.apis]
        self.probe_targets.append(dict(name='postgres',url='',match='pod'+self.pg['metadata']['uid'].replace('-','_'),role='postgres'))
        # Observe both preparation and the actual load. Persistent SQL diagnostic connection.
        config=dict(dsn=f'postgres://stage12:stage12-local-lab@{self.pgip}:5432/lab?sslmode=disable&application_name=stage12_observer',targets=self.probe_targets)
        probe_seconds=job['duration']+(job['recovery']['duration']+300 if job.get('recovery') else 240)
        self.probe,self.probe_name=self.helper('probe','/probe',['-config','/config.json','-duration',str(probe_seconds)+'s','-period','5s'],config,'diagnostics.jsonl',root=True)
        if job.get('legacy_sampler'):self.start_legacy_sampler()
        self.warm()
    def start_legacy_sampler(self):
        remote='/var/local/bpfgo-stage12/'+self.prefix;cmd('docker','exec',NODE,'mkdir','-p',remote)
        local=self.path/'legacy-targets.json';save(local,self.targets);cmd('docker','cp',local,NODE+':'+remote+'/targets.json')
        container=self.pg['status']['containerStatuses'][0]['containerID'].split('://')[1]
        query=(ROOT/'experiments/stage10-snapshot.sql').read_text()
        def loop():
            nonlocal container
            while not self.legacy_stop.is_set():
                started=time.monotonic();result=dict(started=started,utc=now())
                def pg():return cmd('docker','exec',NODE,'crictl','exec',container,'psql','-U','stage12','-d','lab','-At','-c',query,timeout=10)
                def apps():return cmd('docker','exec',NODE,'/usr/local/bin/bpfgo-metricsprobe',remote+'/targets.json',timeout=10)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    tasks={name:pool.submit(fn) for name,fn in [('postgres',pg),('apps',apps)]}
                    for name,f in tasks.items():
                        try:result[name]=json.loads(f.result())
                        except Exception as e:result[name+'_error']=repr(e)
                if 'postgres_error' in result:
                    try:container=json.loads(kube('get','pod','postgres','-o','json',timeout=5))['status']['containerStatuses'][0]['containerID'].split('://')[1]
                    except Exception as e:result['retarget_error']=repr(e)
                result['completed']=time.monotonic();append(self.path/'legacy-sampler.jsonl',result)
                self.legacy_stop.wait(max(0,1-(time.monotonic()-started)))
        self.legacy_thread=threading.Thread(target=loop,daemon=True);self.legacy_thread.start()
        self.event('legacy_sampler_started',note='same Stage10 PostgreSQL SQL and Stage9 metricsprobe at 1Hz; no extra eBPF scrape; original collector sources unchanged')
    def control(self,pool=0):
        def one(t):
            a=time.monotonic()
            body=cmd('docker','exec',NODE,'curl','-fsS','--max-time','5','-H','Content-Type: application/json','-X','POST',
                '--data-binary',json.dumps(dict(pool_ms=pool,sql_ms=0,lease_seconds=120)),f"http://{t['ip']}:8080/experiment",timeout=10)
            return dict(uid=t['pod_uid'],started=a,completed=time.monotonic(),result=json.loads(body))
        with ThreadPoolExecutor(max_workers=8) as executor:acks=list(executor.map(one,self.targets))
        append(self.path/'controls.jsonl',dict(pool_ms=pool,acks=acks));return acks
    def warm(self):
        self.event('warm_started',mode=self.job.get('warm','pool_only'))
        p,name=self.load('warm',[2],3);p.wait(timeout=20)
        time.sleep(12)
        if self.job.get('warm','pool_only') in ('pool_only','sql_all','pool_wait'):
            self.control(1);time.sleep(3);self.control(0);time.sleep(3)
        if self.job.get('warm')=='sql_all':self.sql_warm('sql-warm')
        if self.job.get('warm')=='pool_wait':
            self.event('sham_warm_wait_started',seconds=self.job['warm_wait_seconds'])
            time.sleep(self.job['warm_wait_seconds']);self.event('sham_warm_wait_finished')
        self.event('warm_finished')
    def sql_warm(self,label):
        acks=[]
        for t in self.targets:
            started=time.monotonic()
            body=cmd('docker','exec',NODE,'curl','-fsS','--max-time','65','-X','POST',f"http://{t['ip']}:8080/stage12/warm",timeout=70)
            acks.append(dict(pod=t['pod'],started=started,completed=time.monotonic(),body=json.loads(body)))
        save(self.path/(label+'.json'),acks)
    def recovery(self):
        if not self.job.get('recovery'):return
        plan=self.job['recovery'];self.record_state('pre-recovery');self.event('recovery_quiet_started',plan=plan)
        self.control(0);time.sleep(plan['quiet_seconds'])
        self.event('recovery_quiet_finished')
        if plan.get('warm')=='sql_all':
            try:self.sql_warm('recovery-sql-warm')
            except RuntimeError as error:
                # Preserve an unavailable warm endpoint as a failed procedure;
                # do not retry it or discard the completed main-load evidence.
                save(self.path/'recovery-failure.json',dict(utc=now(),phase='sql_warm',error=repr(error),
                    validation_started=False,protocol_failed=True))
                self.event('recovery_procedure_failed',phase='sql_warm',error=repr(error))
                self.record_state('recovery-failed')
                return
        self.record_state('recovery-start')
        self.event('recovery_load_launch')
        process,name=self.load('recovery',[plan['rate']],plan['duration']);start=time.monotonic();last=start
        while process.poll() is None:
            time.sleep(2)
            if time.monotonic()-last>=60:
                print(json.dumps(dict(case=self.job['name'],phase='recovery',elapsed=round(time.monotonic()-start))),flush=True);last=time.monotonic()
            if time.monotonic()-start>plan['duration']+60:raise RuntimeError('bounded recovery validation failed to finish')
        self.event('recovery_load_finished',returncode=process.returncode)
        self.record_state('recovery-end')
        if process.returncode:raise RuntimeError('recovery driver failed')
        save(self.path/'recovery-complete.json',dict(ok=True,utc=now(),note='Data collection complete; health assessed from raw measurements. Procedure requests no API/PG restart or data reset; automatic restarts are checked from recorded state.'))
    def record_state(self,phase):
        for name,args in [('pods',('get','pods','-o','json')),('events',('get','events','-o','json'))]:
            try:save(self.path/(name+'-'+phase+'.json'),json.loads(kube(*args,timeout=15)))
            except Exception as e:save(self.path/(name+'-'+phase+'-error.json'),dict(error=repr(e)))
        self.record_control_plane(phase)
    def record_control_plane(self,phase):
        if phase not in ('start','after'):return
        started=time.monotonic()
        args=['kubectl','--kubeconfig',CONFIG,'-n','kube-system','get','pods','-o','json']
        try:
            value=subprocess.run(args,capture_output=True,text=True,timeout=10)
            result=dict(returncode=value.returncode,stdout=value.stdout,stderr=value.stderr,seconds=time.monotonic()-started)
        except Exception as error:result=dict(error=repr(error),seconds=time.monotonic()-started)
        save(self.path/('control-plane-'+phase+'.json'),dict(utc=now(),phase=phase,
            purpose='Read-only boundary snapshot after automatic control-plane restarts were observed; outside the scheduled HTTP load interval.',results=dict(pods=result)))
    def capture_logs(self):
        for container in ('postgres',):
            for previous in (False,True):
                args=['logs',container,'--timestamps=true']+(['--previous'] if previous else [])
                try:(self.path/(container+('-previous' if previous else '')+'.log')).write_text(kube(*args,timeout=30))
                except Exception as e:(self.path/(container+('-previous' if previous else '')+'-error.txt')).write_text(repr(e))
        try:(self.path/'api.log').write_text(kube('logs','-l','app=stage12-api','--all-containers=true','--tail=300','--prefix=true',timeout=30))
        except Exception as e:(self.path/'api-log-error.txt').write_text(repr(e))
    def run(self):
        try:
            self.configure();self.record_state('start')
            job=self.job;self.event('load_launch',rates=job['rates'],duration=job['duration'])
            process,name=self.load('main',job['rates'],job['duration'],job.get('step'))
            started=time.monotonic();last=started;state=started
            while process.poll() is None:
                time.sleep(2)
                if time.monotonic()-last>=60:
                    print(json.dumps(dict(case=job['name'],elapsed=round(time.monotonic()-started))),flush=True);last=time.monotonic()
                if time.monotonic()-state>=15:
                    try:append(self.path/'pod-status.jsonl',dict(t=time.monotonic(),utc=now(),pods=json.loads(kube('get','pods','-o','json',timeout=12))))
                    except Exception as e:append(self.path/'pod-status.jsonl',dict(t=time.monotonic(),error=repr(e)))
                    state=time.monotonic()
                if time.monotonic()-started>job['duration']+60:raise RuntimeError('bounded load failed to finish')
            self.event('load_finished',returncode=process.returncode)
            save(self.path/'driver-state.json',json.loads(cmd('docker','inspect',name)))
            save(self.path/'main-complete.json',dict(ok=process.returncode==0,utc=now()))
            if process.returncode==0:self.recovery()
            time.sleep(15);self.record_state('after');self.capture_logs()
            if process.returncode:raise RuntimeError('load driver exited with error')
            save(self.path/'complete.json',dict(ok=True,utc=now()))
        except BaseException as e:
            save(self.path/'failure.json',dict(error=repr(e),traceback=traceback.format_exc(),utc=now()));raise
        finally:self.cleanup()
    def cleanup(self):
        errors=[]
        self.legacy_stop.set()
        if self.legacy_thread:
            self.legacy_thread.join(timeout=20)
            if self.legacy_thread.is_alive():errors.append('legacy sampler did not stop')
        for name in self.helpers:
            try:
                value=json.loads(cmd('docker','inspect',name))[0];assert value['Config']['Labels']['stage12-owner']==BASE.name
                if value['State']['Running']:cmd('docker','stop','-t','15',name,timeout=25)
                save(self.path/(name+'-final.json'),json.loads(cmd('docker','inspect',name)))
                cmd('docker','rm',name)
            except Exception as e:errors.append(str(e))
        for p in self.children:
            try:p.wait(timeout=10)
            except Exception as e:errors.append(str(e))
        for f in self.files:f.close()
        for kind,name in reversed(self.created):
            try:
                value=json.loads(kube('get',kind,name,'-o','json'));assert value['metadata']['labels']['stage12-owner']==BASE.name
                kube('delete',kind,name,'--wait=true','--timeout=120s',timeout=130)
            except Exception as e:errors.append(str(e))
        save(self.path/'cleanup.json',dict(ok=not errors,errors=errors,utc=now()))
        hashes={}
        for p in self.path.iterdir():
            if p.is_file():
                with p.open('rb') as f:hashes[p.name]=hashlib.file_digest(f,'sha256').hexdigest()
        save(self.path/'manifest.json',hashes)
        if errors:raise RuntimeError('Stage12 cleanup failed: '+str(errors))
def main():
    def interrupted(signum,frame):raise RuntimeError('Stage12 interrupted by signal '+str(signum))
    signal.signal(signal.SIGTERM,interrupted)
    p=argparse.ArgumentParser();p.add_argument('plan',type=Path);args=p.parse_args();plan=json.loads(args.plan.read_text())
    save(BASE/(args.plan.stem+'-frozen.json'),dict(plan=plan,utc=now(),sha256=hashlib.sha256(args.plan.read_bytes()).hexdigest()))
    for job in plan['jobs']:
        if job.get('environment','kubernetes')=='kubernetes':cls=Case
        else:
            from stage12_environments import DockerCase,NativeCase
            cls={'docker':DockerCase,'linux':NativeCase}[job['environment']]
        print('START',job,flush=True);cls(job).run();print('DONE',job['name'],flush=True)
if __name__=='__main__':main()
