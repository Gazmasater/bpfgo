"""Resume the unchanged plan from verified complete cases after an API outage.

Retries apply only to read-only Kubernetes API operations outside measurement.
No model, scoring, assignment, or measured record is edited.
"""
import argparse,contextlib,json,shutil,signal,time,os
from pathlib import Path
from stage11 import StabilityExperiment
from stage10 import append,digest
from overload_live import ROOT,save

class ResumedExperiment(StabilityExperiment):
    def __init__(self,plan,source,accept_incomplete=None):
        self.api_retry_phase=None
        super().__init__(plan)
        self.resume_source=source.resolve();self.api_retry_phase=None
        old=json.loads((source/'stage11-plan.json').read_text())
        assert self.stage_plan==old,'plan changed'
        for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json','restoration-verified.json'):
            assert json.loads((source/name).read_text())['ok'],name
        core=('stage11.py','stage11_model.py','stage11_response.py','stage11_eval.py','stage11_data.py')
        for name in core:assert digest(ROOT/'experiments'/name)==digest(source/'source/experiments'/name),'core changed '+name
        completed=json.loads((source/'completed.json').read_text())
        assert completed==[j['name'] for j in plan['jobs'][:len(completed)]],'completed cases are not a plan prefix'
        manifests={}
        for name in completed:
            p=source/name
            assert json.loads((p/'assignment.json').read_text())==plan['jobs'][len(manifests)]
            for file,value in json.loads((p/'manifest.json').read_text()).items():assert digest(p/file)==value,(name,file)
            def immutable_copy(src,dst):
                try:os.link(src,dst)
                except OSError:shutil.copy2(src,dst)
                return dst
            shutil.copytree(p,self.base/name,copy_function=immutable_copy)
            manifests[name]=digest(p/'manifest.json')
        incomplete=None
        if accept_incomplete:
            job=plan['jobs'][len(completed)]
            assert job['name']==accept_incomplete
            from stage11_partial import preserve
            incomplete=preserve(source/accept_incomplete,self.base/accept_incomplete,job)
            completed=completed+[accept_incomplete]
        self.completed=completed;save(self.base/'completed.json',completed)
        if (source/'frozen-model.json').exists():
            for name in ('frozen-model.json','model-freeze.json'):shutil.copy2(source/name,self.base/name)
            self.model=json.loads((self.base/'frozen-model.json').read_text())
        save(self.base/'continuation.json',dict(source=source.relative_to(ROOT).as_posix(),
            original_sha256=digest(source/'original.json'),manifest_sha256=manifests,
            source_core_sha256={name:digest(source/'source/experiments'/name) for name in core},
            accepted_incomplete=accept_incomplete,incomplete_source_sha256=incomplete['original_sha256'] if incomplete else None,
            resumed_t=time.monotonic(),note='Exact copies of complete cases; incomplete held-out case retained if explicitly selected. Frozen plan and core unchanged.'))
    @contextlib.contextmanager
    def api_phase(self,phase):
        previous=self.api_retry_phase;self.api_retry_phase=phase
        try:yield
        finally:self.api_retry_phase=previous
    def kube(self,*args,**kwargs):
        deadline=time.monotonic()+600;attempt=0
        while True:
            try:return super().kube(*args,**kwargs)
            except RuntimeError as e:
                transient=any(s in str(e).lower() for s in ('etcdserver: request timed out','context deadline exceeded',
                    'client.timeout','tls handshake timeout','connection refused','serviceunavailable','unable to connect to the server','unexpected eof'))
                if self.api_retry_phase=='finish_case' and args and args[0]=='wait' and 'timed out waiting for the condition' in str(e):
                    transient=True
                if not self.api_retry_phase or not args or args[0] not in ('get','wait','rollout') or not transient or time.monotonic()>=deadline:raise
                attempt+=1
                append(self.output/'api-read-retries.jsonl',dict(t=time.monotonic(),phase=self.api_retry_phase,args=list(args),attempt=attempt,error=str(e)))
                time.sleep(2)
    def prepare(self):
        with self.api_phase('prepare'):super().prepare()
        assert self.original==json.loads((self.resume_source/'original.json').read_text()),'restored configuration differs'
    def configure(self,name):
        with self.api_phase('configure'):return super().configure(name)
    def finish_case(self,driver):
        with self.api_phase('finish_case'):super().finish_case(driver)
        from stage11_offload import offload_case
        offload_case(self.base,self.output,self.base/'archive-offload.jsonl')
    def cleanup(self):
        with self.api_phase('cleanup'):return super().cleanup()

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);parser.add_argument('--accept-incomplete');args=parser.parse_args()
    source=args.source.resolve();plan=json.loads((source/'stage11-plan.json').read_text())
    run=ResumedExperiment(plan,source,args.accept_incomplete)
    signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(KeyboardInterrupt()))
    try:run.run11()
    except BaseException as e:run.event('aborted',error=repr(e));raise
    finally:run.cleanup()
    print('STAGE11_RESULT '+str(run.base),flush=True)
