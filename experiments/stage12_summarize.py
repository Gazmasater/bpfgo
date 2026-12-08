"""Summarize completed measurements only; preserve raw files and failed attempts."""
import argparse,csv,json,statistics
from pathlib import Path
from stage12_analyze import read,csvsave
from stage12_status import ready,verified_salvage,verified_failed_recovery,verified_preparation_failure,optional

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'experiments/results'/(ROOT/'experiments/stage12-current.txt').read_text().strip()

def container_status(case,phase):
    p=case/('pods-'+phase+'.json')
    if p.exists():
        value=read(p);out={}
        for pod in value['items']:
            name=pod['metadata']['name'];uid=pod['metadata']['uid']
            for c in pod['status'].get('containerStatuses',[]):
                out[name+'/'+c['name']]=dict(uid=uid,restarts=c['restartCount'],running='running' in c['state'],container_id=c.get('containerID'))
        return out
    p=case/('containers-'+phase+'.json')
    if p.exists():return {c['Name']:dict(uid=c['Id'],restarts=c['RestartCount'],running=c['State']['Running'],container_id=c['Id']) for c in read(p)}
    p=case/('units-'+phase+'.json')
    if p.exists():
        out={}
        for name,value in read(p).items():
            if not name.endswith('.service'):continue
            data=dict(line.split('=',1) for line in value.splitlines() if '=' in line)
            out[name]=dict(uid=data.get('InvocationID'),restarts=int(data.get('NRestarts',0)),running=data.get('ActiveState')=='active',container_id=data.get('MainPID'))
        return out
    return None

def compare_states(before,after):
    if not before or not after:return dict(state_evidence_complete=False,restarts=None,identity_changed=None,all_running=None)
    same=set(before)==set(after)
    same_workloads=same and all(before[k]['uid']==after[k]['uid'] for k in before)
    ids_known=all(v.get('container_id') is not None for v in list(before.values())+list(after.values()))
    same_containers=same_workloads and ids_known and all(before[k]['container_id']==after[k]['container_id'] for k in before)
    counters_comparable=same_workloads and all(after[k]['restarts']>=before[k]['restarts'] for k in before)
    changed=True if not same_workloads else not same_containers if ids_known else None
    return dict(state_evidence_complete=ids_known,
        restarts=sum(after[k]['restarts']-before[k]['restarts'] for k in before) if counters_comparable else None,
        identity_changed=changed,all_running=all(v['running'] for v in after.values()))

def observed_restart_lower_bound(case):
    """Observed main-load Pod counters cannot replace an absent final snapshot."""
    path=case/'pod-status.jsonl'
    if not path.exists():return dict(observed_main_restarts_lower_bound=None,observed_main_pg_restarts_lower_bound=None,observed_main_pod_frames=0)
    initial={}
    start=case/'pods-start.json'
    if start.exists():
        for pod in read(start).get('items',[]):
            for c in pod.get('status',{}).get('containerStatuses',[]):
                initial[(pod['metadata']['uid'],c['name'])]=c.get('restartCount',0)
    counts={};pg=set();frames=0
    with path.open() as f:
        for line in f:
            value=json.loads(line)
            if 'pods' not in value:continue
            frames+=1
            for pod in value['pods'].get('items',[]):
                for c in pod.get('status',{}).get('containerStatuses',[]):
                    key=(pod['metadata']['uid'],c['name'])
                    if 'restartCount' not in c:continue
                    counts[key]=max(counts.get(key,0),max(0,c['restartCount']-initial.get(key,0)))
                    if pod['metadata']['name']=='postgres':pg.add(key)
    return dict(observed_main_restarts_lower_bound=sum(counts.values()) if counts else None,
                observed_main_pg_restarts_lower_bound=sum(counts[k] for k in pg) if pg else None,
                observed_main_pod_frames=frames)

def rate_verified_window(path,total_rps,duration=None,start_second=0):
    with path.open() as f:
        h=[{k:float(v) if v else None for k,v in r.items()} for r in csv.DictReader(f)]
    if duration is not None:h=[r for r in h if start_second<=r['second']<duration]
    for i in range(len(h)-59):
        w=h[i:i+60]
        if w[-1]['second']-w[0]['second']!=59:continue
        if not all(v['p95_ms'] is not None and v['p95_ms']<200 and v['errors']==0 and v['dropped']==0 for v in w):continue
        ratio={k:sum(v[k] for v in w)/(60*total_rps) for k in ('scheduled','started','success')}
        if min(ratio.values())>=.95:return dict(end_second=w[-1]['second']+1,**ratio)
    return None

def summarize(base=BASE):
    out=base/'analysis';out.mkdir(exist_ok=True)
    cases=[];failures=[];recoveries=[];windows=[];preparation_failures=[]
    for case in sorted(base.iterdir()):
        if not case.is_dir() or not (case/'assignment.json').exists():continue
        job=read(case/'assignment.json')
        if (case/'failure.json').exists():failures.append(dict(name=case.name,**read(case/'failure.json')))
        if verified_preparation_failure(case):
            preparation_failures.append(dict(name=case.name,study=job.get('study'),warm=job.get('warm'),repeat=job.get('repeat'),
                main_observation_available=False,reason=read(case/'preparation-failure-assessment.json')['reason']))
        if not ready(case):continue
        p=case/'analysis/summary.json'
        if not p.exists():continue
        x=read(p);state=compare_states(container_status(case,'start'),container_status(case,'after'))
        x['measurement_salvaged']=verified_salvage(case)
        x['failed_recovery_main_verified']=verified_failed_recovery(case)
        x['orchestration_failed']=(case/'failure.json').exists()
        x.update(observed_restart_lower_bound(case))
        x['configured_total_rps']=job['rates'][0]*job['pods'] if len(job['rates'])==1 else None
        x.update(state);full=x.pop('full_window',{})
        x.update({'full_'+k:v for k,v in full.items() if k not in ('window','start','end')})
        cohort=x.pop('scheduled_cohort',{})
        x.update({'cohort_'+k:v for k,v in cohort.items()})
        if cohort:
            x['cohort_scheduled_rps']=cohort['scheduled']/job['duration']
            x['cohort_success_rps']=cohort['success']/job['duration']
        for k in ('rates','recovery'):
            if k in x:x[k]=json.dumps(x[k],sort_keys=True)
        cases.append(x)
        w=case/'analysis/http-windows.csv'
        if w.exists():
            with w.open() as f:windows.extend(dict(name=case.name,**r) for r in csv.DictReader(f))
        rp=case/'analysis-recovery/summary.json'
        failed_reset=optional(case/'recovery-failure.json') or optional(case/'recovery-failure-assessment.json')
        if job.get('recovery') and not rp.exists() and not failed_reset and verified_salvage(case):
            recoveries.append(dict(name=case.name,protocol_failed=None,recovery_validation_started=False,
                outcome='unavailable_technical_failure',health_pass=None,http_60s_pass=None,load_verified_health_pass=None,
                healthy_reset_without_any_restart=None,state_evidence_complete=False,restarts=None,
                identity_changed=None,all_running=None,
                reason='Main load verified; controller failed before the recovery procedure. No recovery outcome was observed.'))
        if failed_reset and not rp.exists():
            history=compare_states(container_status(case,'start'),container_status(case,'pre-recovery'))
            reset=compare_states(container_status(case,'pre-recovery'),container_status(case,'recovery-failed'))
            recoveries.append(dict(name=case.name,protocol_failed=True,recovery_validation_started=False,
                failure_phase=failed_reset.get('phase','sql_warm'),failure=failed_reset.get('error',failed_reset.get('reason')),
                health_pass=False,http_60s_pass=None,load_verified_health_pass=False,
                healthy_reset_without_any_restart=False,state_evidence_complete=False,restarts=None,
                identity_changed=None,all_running=None,
                automatic_restarts_during_history=history['restarts'],identity_changed_during_history=history['identity_changed'],
                automatic_restarts_during_reset=reset['restarts'],identity_changed_during_reset=reset['identity_changed']))
        if rp.exists():
            r=read(rp);rs=compare_states(container_status(case,'recovery-start'),container_status(case,'recovery-end'))
            history=compare_states(container_status(case,'start'),container_status(case,'pre-recovery'))
            reset=compare_states(container_status(case,'pre-recovery'),container_status(case,'recovery-start'))
            healthy=r['full_window']['longest_healthy_streak_seconds']>=60
            passed=healthy and rs['state_evidence_complete'] and rs['restarts']==0 and not rs['identity_changed'] and rs['all_running']
            rate_check=rate_verified_window(case/'analysis-recovery/http-1s.csv',job['recovery']['rate']*job['pods'],job['recovery']['duration'])
            terminal_check=rate_verified_window(case/'analysis-recovery/http-1s.csv',job['recovery']['rate']*job['pods'],
                job['recovery']['duration'],start_second=job['recovery']['duration']-60)
            recoveries.append(dict(name=case.name,protocol_failed=False,recovery_validation_started=True,health_pass=passed,http_60s_pass=healthy,**rs,
                load_verified_health_pass=passed and rate_check is not None,rate_verification=json.dumps(rate_check),
                terminal_load_verified_health_pass=passed and terminal_check is not None,terminal_rate_verification=json.dumps(terminal_check),
                terminal_criterion_status='Secondary descriptive check added after the five history results; original any-60s primary criterion is unchanged.',
                first_healthy_60_end_second=r['full_window']['first_healthy_60_end_second'],
                recovery_error_fraction=r['full_window']['error_fraction'],recovery_slo_seconds=r['full_window']['slo_seconds'],
                automatic_restarts_during_history=history['restarts'],identity_changed_during_history=history['identity_changed'],
                automatic_restarts_during_reset=reset['restarts'],identity_changed_during_reset=reset['identity_changed'],
                healthy_reset_without_any_restart=passed and rate_check is not None and reset['state_evidence_complete'] and reset['restarts']==0 and not reset['identity_changed'] and history['state_evidence_complete'] and history['restarts']==0 and not history['identity_changed'],
                pg_sample_fraction=r['pg_sample_fraction'],api_complete_sample_fraction=r['api_complete_sample_fraction'],
                queue_wait_seconds_per_second_max=r['db_wait_seconds_per_second_max']))
    csvsave(out/'case-summary.csv',cases);csvsave(out/'http-windows.csv',windows);csvsave(out/'recovery-validation.csv',recoveries)
    csvsave(out/'preparation-failures.csv',preparation_failures)
    (out/'failures.json').write_text(json.dumps(failures,indent=2)+'\n')
    (out/'summary.json').write_text(json.dumps(dict(completed_analyzed=len(cases),salvaged_observations=sum(c['measurement_salvaged'] for c in cases),
        verified_failed_recovery_mains=sum(c['failed_recovery_main_verified'] for c in cases),recorded_failure_files=len(failures),
        verified_preparation_failures=preparation_failures,
        recovery_procedure_failures=sum(bool(r.get('protocol_failed')) for r in recoveries),
        technical_failures=len(failures),failure_count_note='Legacy technical_failures field counts failure.json files; an explicitly verified failed recovery procedure is separately classified and is not discarded.',cases=cases,recoveries=recoveries),indent=2)+'\n')
    print(json.dumps(dict(completed_analyzed=len(cases),recorded_failure_files=len(failures),recoveries=recoveries)))
    return cases

if __name__=='__main__':summarize()
