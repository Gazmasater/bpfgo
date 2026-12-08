"""Equivalent application/DB binaries in Docker and native WSL2 Linux processes."""
import json,os,signal,subprocess,time,hashlib,urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from stage12_run import Case,BASE,ROOT,NODE,IMAGE,PGIMAGE,cmd,save,append,now,init_sql

def api_env(job,name,dsn,port=8080):
    x=dict(DATABASE_URL=dsn,POD_NAME=name,GOMEMLIMIT='96MiB',DB_MAX_OPEN_CONNS='4',DB_MAX_IDLE_CONNS='4',LAB_EXPERIMENT_STAGE10='1',LAB_STAGE12_DIAGNOSTICS='1',LAB_LISTEN_ADDR=f':{port}')
    if 'lifetime' in job:x['LAB_STAGE12_LIFETIME']=job['lifetime']
    return x
PG_ARGS=['-c','shared_buffers=128MB','-c','max_connections=250','-c','shared_preload_libraries=pg_stat_statements','-c','pg_stat_statements.track=top','-c','log_connections=on','-c','log_disconnections=on','-c','track_io_timing=on']

class DockerCase(Case):
    def configure(self):
        self.pgname=self.prefix+'-pg';job=self.job
        self.volume=self.prefix+'-data';cmd('docker','volume','create','--label','stage12-owner='+BASE.name,self.volume)
        self.event('volume_created',volume=self.volume)
        cmd('docker','run','-d','--name',self.pgname,'--label','stage12-owner='+BASE.name,'--network','kind',
            '--cpus',job.get('pg_cpu',.25),'--memory','1g','--memory-swap','1g',
            '-e','POSTGRES_USER=stage12','-e','POSTGRES_PASSWORD=stage12-local-lab','-e','POSTGRES_DB=lab','-e','PGDATA=/var/lib/postgresql/data/pgdata',
            '-v',self.volume+':/var/lib/postgresql/data',PGIMAGE,*PG_ARGS)
        self.helpers.append(self.pgname)
        for i in range(120):
            try:cmd('docker','exec',self.pgname,'pg_isready','-h','127.0.0.1','-U','stage12','-d','lab',timeout=5);break
            except Exception:time.sleep(1)
        else:raise RuntimeError('Docker PostgreSQL did not start')
        cmd('docker','exec','-i',self.pgname,'psql','-U','stage12','-d','lab','-v','ON_ERROR_STOP=1',input=init_sql())
        pg=json.loads(cmd('docker','inspect',self.pgname))[0];self.pgip=pg['NetworkSettings']['Networks']['kind']['IPAddress']
        save(self.path/'postgres-before.json',pg)
        self.targets=[];self.probe_targets=[];self.api_names=[]
        for i in range(job['pods']):
            name=self.prefix+f'-api-{i:02}';env=api_env(job,name,f'postgres://stage12:stage12-local-lab@{self.pgip}:5432/lab?sslmode=disable')
            flags=[x for k,v in env.items() for x in ('-e',k+'='+v)]
            cmd('docker','run','-d','--name',name,'--label','stage12-owner='+BASE.name,'--network','kind','--cpus','.5','--memory','128m','--memory-swap','128m',*flags,IMAGE)
            self.helpers.append(name);self.api_names.append(name)
            value=json.loads(cmd('docker','inspect',name))[0];ip=value['NetworkSettings']['Networks']['kind']['IPAddress'];uid=value['Id']
            self.targets.append(dict(pod=name,pod_uid=uid,ip=ip,url=f'http://{ip}:8080/api/items/1'))
            self.probe_targets.append(dict(name=name,url=f'http://{ip}:8080',match=uid,role='api'))
        self.probe_targets.append(dict(name=self.pgname,url='',match=pg['Id'],role='postgres'))
        save(self.path/'api-before.json',json.loads(cmd('docker','inspect',*self.api_names)))
        config=dict(dsn=f'postgres://stage12:stage12-local-lab@{self.pgip}:5432/lab?sslmode=disable&application_name=stage12_observer',targets=self.probe_targets)
        self.probe,self.probe_name=self.helper('probe','/probe',['-config','/config.json','-duration',str(job['duration']+240)+'s','-period','5s'],config,'diagnostics.jsonl',root=True)
        for t in self.targets:cmd('docker','exec',NODE,'curl','-fsS','--max-time','5',f"http://{t['ip']}:8080/readyz")
        self.warm()
    def record_state(self,phase):
        save(self.path/('containers-'+phase+'.json'),json.loads(cmd('docker','inspect',self.pgname,*self.api_names)))
        self.record_control_plane(phase)
    def capture_logs(self):
        for name in (self.pgname,*self.api_names):
            r=subprocess.run(['docker','logs','--timestamps',name],capture_output=True,timeout=30)
            (self.path/(name+'.log')).write_bytes(r.stdout+r.stderr)
    def run(self):
        # The common run loop's Kubernetes status poll is replaced by Docker snapshots.
        return run_non_kubernetes(self)
    def cleanup(self):
        # Data volume remains as a documented raw artifact; no unrelated volume cleanup.
        if hasattr(self,'volume'):save(self.path/'data-volume.json',dict(name=self.volume,retained=True))
        super().cleanup()

class NativeCase(Case):
    def __init__(self,job):
        super().__init__(job);self.units=[];self.native_root=Path('/var/lib/bpfgo-stage12/runtime/postgres-rootfs')
    def native_psql(self,sql,database='lab'):
        return cmd('env','PGPASSWORD=stage12-local-lab','chroot','--userspec=70:70',self.native_root,'/usr/local/bin/psql','-h','127.0.0.1','-p','15432','-U','stage12','-d',database,'-v','ON_ERROR_STOP=1','-At',input=sql)
    def start_unit(self,name,args,cpu,memory,env=None,user=None):
        flags=['--unit',name,'--quiet','--service-type=exec','--property',f'CPUQuota={cpu*100:g}%',
            '--property',f'MemoryMax={memory}','--property','MemorySwapMax=0','--property',f'RuntimeMaxSec={self.job["duration"]+600}']
        if user:args=['setpriv','--reuid='+str(user),'--regid='+str(user),'--clear-groups',*args]
        for k,v in (env or {}).items():flags+=['--setenv',k+'='+v]
        self.units.append(name+'.service')
        try:cmd('systemd-run',*flags,*args)
        except Exception:
            (self.path/(name+'-start-failure.log')).write_text(cmd('journalctl','-u',name+'.service','--no-pager','-o','short-iso-precise',check=False))
            raise
    def configure(self):
        job=self.job;data=self.native_root/'stage12'/self.prefix
        data.mkdir();os.chown(data,70,70)
        init=cmd('chroot','--userspec=70:70',self.native_root,'/usr/local/bin/initdb','-D','/stage12/'+self.prefix,'--username=stage12','--pwfile=/stage12/password','--auth-host=scram-sha-256','--auth-local=trust',timeout=60)
        (self.path/'initdb.log').write_text(init)
        self.pgname=self.prefix+'-pg'
        self.start_unit(self.pgname,['chroot','--userspec=70:70',str(self.native_root),'/usr/local/bin/postgres','-D','/stage12/'+self.prefix,'-p','15432','-h','127.0.0.1',*PG_ARGS],job.get('pg_cpu',.25),'1G')
        for i in range(90):
            try:self.native_psql('SELECT 1','postgres');break
            except Exception:time.sleep(1)
        else:raise RuntimeError('Native PostgreSQL did not start')
        # initdb creates postgres, not lab; create the same database before schema setup.
        cmd('env','PGPASSWORD=stage12-local-lab','chroot','--userspec=70:70',self.native_root,'/usr/local/bin/createdb','-h','127.0.0.1','-p','15432','-U','stage12','lab')
        self.native_psql(init_sql())
        self.targets=[];self.probe_targets=[];self.api_names=[]
        for i in range(job['pods']):
            name=self.prefix+f'-api-{i:02}';port=18100+i;env=api_env(job,name,'postgres://stage12:stage12-local-lab@127.0.0.1:15432/lab?sslmode=disable',port)
            self.start_unit(name,[str(ROOT/'bin/stage12/lab')],.5,'128M',env,user=65532);self.api_names.append(name)
            self.targets.append(dict(pod=name,pod_uid=name,ip='127.0.0.1',port=port,url=f'http://127.0.0.1:{port}/api/items/1'))
            self.probe_targets.append(dict(name=name,url=f'http://127.0.0.1:{port}',match=name+'.service',role='api'))
        self.probe_targets.append(dict(name=self.pgname,url='',match=self.pgname+'.service',role='postgres'))
        config=dict(dsn='postgres://stage12:stage12-local-lab@127.0.0.1:15432/lab?sslmode=disable&application_name=stage12_observer',targets=self.probe_targets)
        self.probe,self.probe_name=self.helper('probe','/probe',['-config','/config.json','-duration',str(job['duration']+240)+'s','-period','5s'],config,'diagnostics.jsonl',root=True)
        for t in self.targets:
            deadline=time.monotonic()+120
            while True:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{t['port']}/readyz",timeout=5) as r:assert r.status==200
                    break
                except Exception:
                    if time.monotonic()>deadline:raise
                    time.sleep(.5)
        self.warm()
    def helper(self,role,program,args,config,stdout,root=False,duration=None):
        name=self.prefix+'-'+role;source=self.path/(role+'-config.json');save(source,config)
        args=[str(source) if a=='/config.json' else a for a in args]
        out=(self.path/stdout).open('wb');err=(self.path/(role+'.stderr')).open('wb');self.files += [out,err]
        command=['systemd-run','--quiet','--scope','--unit',name,'--property','CPUQuota=100%','--property','MemoryMax=512M',str(ROOT/'bin/stage12'/program.lstrip('/')),*args]
        p=subprocess.Popen(command,stdout=out,stderr=err);self.children.append(p);self.units.append(name+'.scope')
        self.event('helper_started',role=role,name=name,pid=p.pid);return p,name
    def control(self,pool=0):
        def one(t):
            a=time.monotonic();request=urllib.request.Request(f"http://127.0.0.1:{t['port']}/experiment",data=json.dumps(dict(pool_ms=pool,sql_ms=0,lease_seconds=120)).encode(),headers={'Content-Type':'application/json'})
            with urllib.request.urlopen(request,timeout=5) as r:body=json.load(r)
            return dict(uid=t['pod_uid'],started=a,completed=time.monotonic(),result=body)
        with ThreadPoolExecutor(max_workers=8) as executor:acks=list(executor.map(one,self.targets))
        append(self.path/'controls.jsonl',dict(pool_ms=pool,acks=acks));return acks
    def warm(self):
        self.event('warm_started',mode=self.job.get('warm','pool_only'))
        p,name=self.load('warm',[2],3);p.wait(timeout=20);time.sleep(12)
        if self.job.get('warm','pool_only') in ('pool_only','sql_all'):self.control(1);time.sleep(3);self.control(0);time.sleep(3)
        if self.job.get('warm')=='sql_all':
            acks=[]
            for t in self.targets:
                a=time.monotonic();request=urllib.request.Request(f"http://127.0.0.1:{t['port']}/stage12/warm",data=b'')
                with urllib.request.urlopen(request,timeout=65) as r:body=json.load(r)
                acks.append(dict(pod=t['pod'],started=a,completed=time.monotonic(),body=body))
            save(self.path/'sql-warm.json',acks)
        self.event('warm_finished')
    def record_state(self,phase):
        save(self.path/('units-'+phase+'.json'),{u:cmd('systemctl','show',u,check=False) for u in self.units})
        self.record_control_plane(phase)
    def capture_logs(self):
        for u in self.units:
            if u.endswith('.service'):(self.path/(u+'.log')).write_text(cmd('journalctl','-u',u,'--no-pager','-o','short-iso-precise',timeout=30))
    def run(self):return run_non_kubernetes(self)
    def cleanup(self):
        errors=[]
        for u in reversed(self.units):
            try:
                assert u.startswith(self.prefix+'-')
                cmd('systemctl','stop',u,check=False,timeout=30)
                cmd('systemctl','reset-failed',u,check=False)
            except Exception as e:errors.append(str(e))
        for p in self.children:
            try:p.wait(timeout=10)
            except Exception as e:errors.append(str(e))
        for f in self.files:f.close()
        save(self.path/'cleanup.json',dict(ok=not errors,errors=errors,utc=now()))
        hashes={}
        for p in self.path.iterdir():
            if p.is_file():
                with p.open('rb') as f:hashes[p.name]=hashlib.file_digest(f,'sha256').hexdigest()
        save(self.path/'manifest.json',hashes)
        if errors:raise RuntimeError(str(errors))

def run_non_kubernetes(self):
    import traceback
    try:
        self.configure();self.record_state('start');job=self.job;self.event('load_launch',rates=job['rates'],duration=job['duration'])
        process,name=self.load('main',job['rates'],job['duration'],job.get('step'));started=time.monotonic();last=started
        while process.poll() is None:
            time.sleep(2)
            if time.monotonic()-last>=60:
                print(json.dumps(dict(case=job['name'],elapsed=round(time.monotonic()-started))),flush=True);last=time.monotonic()
            if time.monotonic()-started>job['duration']+60:raise RuntimeError('bounded load failed to finish')
        self.event('load_finished',returncode=process.returncode)
        if isinstance(self,DockerCase):save(self.path/'driver-state.json',json.loads(cmd('docker','inspect',name)))
        time.sleep(15);self.record_state('after');self.capture_logs()
        if process.returncode:raise RuntimeError('load driver exited with error')
        save(self.path/'complete.json',dict(ok=True,utc=now()))
    except BaseException as e:
        save(self.path/'failure.json',dict(error=repr(e),traceback=traceback.format_exc(),utc=now()));raise
    finally:self.cleanup()
