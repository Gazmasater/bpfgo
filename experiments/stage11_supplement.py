"""One separately reported load repeat; never replaces truncated primary run-039."""
import copy,json,signal,sys
from pathlib import Path
from stage11 import StabilityExperiment
from stage11_resume import ResumedExperiment
from stage10 import digest
from overload_live import ROOT,save

class Supplement(ResumedExperiment):
    def __init__(self,source):
        self.api_retry_phase=None;self.resume_source=source.resolve()
        old=json.loads((source/'stage11-plan.json').read_text())
        assert len(json.loads((source/'completed.json').read_text()))==len(old['jobs'])
        for name in ('cleanup.json','function-cleanup.json','extension-cleanup.json','restoration-verified.json'):
            assert json.loads((source/name).read_text())['ok']
        job=copy.deepcopy(next(j for j in old['jobs'] if j['name']=='run-039'))
        assert job['scenario']=='load' and job['split']=='test'
        job.update(name='run-067',repeat=5)
        plan=dict(old,jobs=[job],supplemental_source=source.relative_to(ROOT).as_posix(),supplemental_original_job='run-039')
        StabilityExperiment.__init__(self,plan)
        for name in ('frozen-model.json','model-freeze.json'):(self.base/name).write_bytes((source/name).read_bytes())
        self.model=json.loads((self.base/'frozen-model.json').read_text())
        freeze=json.loads((self.base/'model-freeze.json').read_text())
        for name,value in freeze['sources'].items():assert digest(ROOT/'experiments'/name)==value
        save(self.base/'supplement.json',dict(source=plan['supplemental_source'],original_job='run-039',model_sha256=digest(self.base/'frozen-model.json'),
            note='Additional independent load repeat; primary partial attempt is retained and primary scores are unchanged'))

if __name__=='__main__':
    run=Supplement(Path(sys.argv[1]).resolve())
    signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(KeyboardInterrupt()))
    try:run.run11()
    except BaseException as e:run.event('aborted',error=repr(e));raise
    finally:run.cleanup()
    print('STAGE11_SUPPLEMENT '+str(run.base),flush=True)
