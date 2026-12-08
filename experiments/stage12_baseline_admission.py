"""Evaluate the registered terminal-window check on all ten future sham runs."""
import csv,json
from stage12_analyze import read,csvsave
from stage12_summarize import BASE,container_status,compare_states,rate_verified_window
from stage12_status import ready,verified_preparation_failure


def main():
    registration=read(BASE/'baseline-admission-registration.json')
    output=[]
    for name in registration['cases']:
        case=BASE/name;job=read(case/'assignment.json')
        if verified_preparation_failure(case):
            output.append(dict(name=name,warm=job['warm'],repeat=job['repeat'],
                terminal_http_pass=None,process_state_pass=None,admission_pass=False,
                main_observation_available=False,outcome='preparation_failed_before_assigned_sql_intervention',
                reason=read(case/'preparation-failure-assessment.json')['reason']))
            continue
        assert ready(case),'Preserve and review any unsuccessful collection before evaluating admission: '+name
        state=compare_states(container_status(case,'start'),container_status(case,'after'))
        check=rate_verified_window(case/'analysis/http-1s.csv',job['rates'][0]*job['pods'],
            duration=job['duration'],start_second=job['duration']-60)
        with (case/'analysis/diagnostics.csv').open() as source:
            d=[r for r in csv.DictReader(source) if job['duration']-60<=float(r['seconds'])<job['duration']]
        state_ok=state['state_evidence_complete'] and state['restarts']==0 and not state['identity_changed'] and state['all_running']
        pg_known=sum(r.get('pg_sample_ok')=='True' for r in d)
        api_known=sum(float(r.get('api_samples') or 0)==job['pods'] for r in d)
        waits=[float(r['db_wait_seconds_per_second']) for r in d if r.get('db_wait_seconds_per_second')]
        # Diagnostic checks are reported separately: their thresholds were not
        # part of the registered HTTP/process admission criterion.
        output.append(dict(name=name,warm=job['warm'],repeat=job['repeat'],
            main_observation_available=True,outcome='measured',
            terminal_http_pass=check is not None,process_state_pass=state_ok,
            admission_pass=check is not None and state_ok,rate_verification=json.dumps(check),
            **state,terminal_diagnostic_samples=len(d),terminal_pg_valid_samples=pg_known,
            terminal_api_complete_samples=api_known,terminal_wait_rate_known_samples=len(waits),
            terminal_wait_rate_max_s_per_s=max(waits) if waits else None))
    csvsave(BASE/'analysis/baseline-admission.csv',output)
    counts={mode:dict(attempts=sum(r['warm']==mode for r in output),main_observations=sum(r['warm']==mode and r['main_observation_available'] for r in output),
        admitted=sum(r['warm']==mode and r['admission_pass'] for r in output)) for mode in ('sql_all','pool_wait')}
    (BASE/'analysis/baseline-admission-summary.json').write_text(json.dumps(dict(
        registration=registration,counts=counts,
        limitation='Registered before these ten sham cases began, after the history results. A failed preparation is not admitted, but its unobserved HTTP outcome is unknown, not zero or 100% errors; the assigned SQL intervention may not have occurred. The host readiness gate occurred once before the original series; a further quiet gate precedes continuation after technical failure. It does not validate every step of the broader draft recovery protocol or long-term stability. All ten planned outcomes remain included.'),indent=2)+'\n')
    print(json.dumps(dict(baseline_admission=counts)))


if __name__=='__main__':main()
