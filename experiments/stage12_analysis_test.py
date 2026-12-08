"""Boundary cases important for interpreting real measurements, not forecast tests."""
import unittest,tempfile,json,hashlib
from pathlib import Path
from stage12_analyze import http_window,csvsave,known_sum,number,histogram_delta,api_process_births
from stage12_summarize import rate_verified_window,compare_states,observed_restart_lower_bound
from stage12_mechanisms import degradation_episodes
from stage12_scope_analysis import group_row,block_io_deltas
from stage12_resource_audit import resource_groups
from stage12_verify import prefix_sha
from stage12_status import ready,settled,unresolved_failure,verified_salvage,verified_failed_recovery,verified_preparation_failure
from stage12_network_analysis import conntrack_stats

def second(t,errors=0,dropped=0,p95=20,completed=10,scheduled=10):
    return dict(second=t,completed=completed,dropped=dropped,errors=errors,
                scheduled=scheduled,success=completed-dropped-errors,p95_ms=p95)

class WindowInterpretation(unittest.TestCase):
    def test_guest_device_counters_are_separate_and_reset_is_unknown(self):
        before='8:48 rbytes=100 wbytes=200\n8:80 rbytes=50 wbytes=10\n'
        after='8:48 rbytes=130 wbytes=190\n8:80 rbytes=80 wbytes=15\n8:96 rbytes=99\n'
        values={r['device']:r for r in block_io_deltas(before,after)}
        self.assertEqual(values['8:48']['rbytes_delta'],30)
        self.assertIsNone(values['8:48']['wbytes_delta'])
        self.assertEqual(values['8:80']['wbytes_delta'],5)
        self.assertIsNone(values['8:96']['rbytes_delta'])
        self.assertEqual(block_io_deltas(before,'ERROR: unavailable'),[])

    def test_unrecorded_refault_counters_are_not_zero(self):
        sample={'memory.stat':'workingset_refault_file 12\npgscan_direct 20\n'}
        self.assertIsNone(group_row('/x',{},sample)['memory_stat_workingset_refault_file_delta'])
        previous={'memory.stat':'workingset_refault_file 10\npgscan_direct 25\n'}
        result=group_row('/x',previous,sample)
        self.assertEqual(result['memory_stat_workingset_refault_file_delta'],2)
        self.assertIsNone(result['memory_stat_pgscan_direct_delta'])

    def test_early_healthy_minute_does_not_certify_the_terminal_minute(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'unit-fixture.csv'
            csvsave(path,[dict(second(i,p95=300 if i==78 else 20),started=10) for i in range(120)])
            self.assertIsNotNone(rate_verified_window(path,10,duration=120))
            self.assertIsNone(rate_verified_window(path,10,duration=120,start_second=60))

    def test_failed_reset_keeps_verified_main_but_never_invents_validation(self):
        with tempfile.TemporaryDirectory() as d:
            case=Path(d);(case/'failure.json').write_text('{"error":"SQL warm HTTP503"}')
            (case/'cleanup.json').write_text('{"ok":true}')
            self.assertFalse(ready(case))
            checks={k:True for k in ('driver_exit_zero','full_duration','contiguous_sequences','raw_manifest_verified','cleanup_complete')}
            assessment=dict(valid_main_observation=True,recovery_observed_failed=True,checks=checks)
            (case/'recovery-failure-assessment.json').write_text(json.dumps(assessment))
            self.assertTrue(verified_failed_recovery(case));self.assertTrue(ready(case));self.assertFalse(unresolved_failure(case))
            self.assertTrue((case/'failure.json').exists());self.assertFalse((case/'recovery-complete.json').exists())
            assessment['checks']['contiguous_sequences']=False
            (case/'recovery-failure-assessment.json').write_text(json.dumps(assessment))
            self.assertFalse(ready(case));self.assertTrue(unresolved_failure(case))

    def test_conntrack_entries_are_not_added_across_cpu_rows(self):
        value=conntrack_stats('entries drop insert_failed\n00000010 00000001 00000000\n00000010 00000002 00000001\nTCP: inuse 3\n')
        self.assertNotIn('ct_entries',value)
        self.assertEqual(value['ct_drop'],3)
        self.assertEqual(value['ct_insert_failed'],1)
        self.assertEqual(value['ct_cpu_rows'],2)

    def test_partial_restart_evidence_is_lower_bound_not_final_state(self):
        with tempfile.TemporaryDirectory() as d:
            case=Path(d)
            def pod(n):return dict(metadata=dict(uid='same-pod',name='postgres'),status=dict(containerStatuses=[dict(name='postgres',restartCount=n)]))
            (case/'pods-start.json').write_text(json.dumps(dict(items=[pod(1)])))
            (case/'pod-status.jsonl').write_text('\n'.join(json.dumps(dict(pods=dict(items=[pod(n)]))) for n in (1,3,3))+'\n')
            x=observed_restart_lower_bound(case)
            self.assertEqual(x['observed_main_pg_restarts_lower_bound'],2)
            self.assertEqual(x['observed_main_pod_frames'],3)
            self.assertFalse(compare_states({'pg':{}},None)['state_evidence_complete'])

    def test_failed_orchestration_requires_explicit_complete_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            case=Path(d)
            (case/'failure.json').write_text('{}')
            (case/'cleanup.json').write_text('{"ok":false}')
            self.assertFalse(ready(case));self.assertTrue(unresolved_failure(case))
            checks={k:True for k in ('driver_exit_zero','full_duration','contiguous_sequences','raw_manifest_verified','cleanup_recovered')}
            (case/'salvage-assessment.json').write_text(json.dumps(dict(valid_observation=True,orchestration_complete=False,checks=checks)))
            self.assertTrue(verified_salvage(case));self.assertFalse(ready(case))
            (case/'cleanup-recovery.json').write_text('{"ok":true}')
            self.assertTrue(ready(case));self.assertFalse(unresolved_failure(case))
            self.assertTrue((case/'failure.json').exists())
            self.assertFalse(json.loads((case/'cleanup.json').read_text())['ok'])

    def test_api_birth_uses_field_22_and_excludes_sandbox(self):
        def stat(comm,ticks):return '10 ('+comm+') '+' '.join(['S']+['0']*18+[str(ticks)])
        processes=[dict(target='api-1',files={'stat':stat('pause',100)}),
                   dict(target='api-1',files={'stat':stat('lab',12345)})]
        self.assertEqual(api_process_births(processes,100),{'api-1':123.45})
        self.assertEqual(api_process_births(processes,None),{})

    def test_kubernetes_sandbox_is_not_an_additional_api(self):
        frame={'processes':[
            dict(target='api-1',cgroup='/pod/api',files={'stat':'100 (lab) S'}),
            dict(target='api-1',cgroup='/pod/sandbox',files={'stat':'99 (pause) S'}),
            dict(target='postgres',cgroup='/pg/db',files={'stat':'200 (postgres) S'})]}
        groups,targets,commands=resource_groups(frame)
        self.assertEqual(len(groups['api']),2)
        self.assertEqual(targets,{'api-1'})
        self.assertEqual(commands['/pod/sandbox'],{'pause'})

    def test_scope_counter_history_is_not_a_new_event(self):
        value={'memory.events.local':'max 83493\noom 0\n',
               'memory.pressure':'some avg10=0.00 total=1000\n',
               'memory.max':'max'}
        first=group_row('/',None,value)
        self.assertIsNone(first['memory_local_max_delta'])
        unchanged=group_row('/',value,value)
        self.assertEqual(unchanged['memory_local_max_delta'],0)
        self.assertEqual(unchanged['memory_some_stall_us_delta'],0)
        self.assertIsNone(unchanged['memory_local_high_delta'])
        self.assertTrue(unchanged['memory_max_unlimited'])
        reset=group_row('/',value,dict(value,**{'memory.events.local':'max 2\n'}))
        self.assertIsNone(reset['memory_local_max_delta'])

    def test_episode_recovery_requires_observed_validation(self):
        h=[dict(second(i,p95=300 if i<5 else 20),started=10) for i in range(70)]
        a=degradation_episodes(h,70,10)
        self.assertEqual(len(a),1);self.assertEqual(a[0]['recovery_time_s'],5)
        self.assertEqual(a[0]['validated_end_s'],65)
        self.assertTrue(degradation_episodes(h,60,10)[0]['right_censored'])
        self.assertIsNone(degradation_episodes(h,60,10)[0]['recovery_time_s'])
        self.assertTrue(degradation_episodes(h,70,20)[0]['right_censored'])

    def test_histogram_old_pause_is_not_a_new_pause(self):
        a={'app':{'gc':dict(buckets=[0,.01,1],counts=[10,1])}}
        b={'app':{'gc':dict(buckets=[0,.01,1],counts=[11,1])}}
        self.assertEqual(histogram_delta(a,b,'gc'),(1,.01))
        self.assertEqual(histogram_delta(a,a,'gc'),(0,0))
        self.assertEqual(histogram_delta(b,a,'gc'),(None,None))
        self.assertEqual(histogram_delta(a,{},'gc'),(None,None))

    def test_missing_resource_counter_is_not_zero(self):
        self.assertIsNone(known_sum([]))
        self.assertIsNone(known_sum([0,None]))
        self.assertIsNone(number('ERROR: unavailable'))
        self.assertEqual(known_sum([0,2]),2)

    def test_dropped_are_not_http_responses(self):
        x=http_window([second(0,errors=2,dropped=4)],0,1)
        self.assertEqual(x['http_completed'],6)
        self.assertAlmostEqual(x['error_fraction'],2/6)
        self.assertEqual(x['dropped'],4)

    def test_error_interrupts_healthy_run(self):
        a=[second(i,errors=int(i==40)) for i in range(120)]
        x=http_window(a,0,120)
        self.assertEqual(x['longest_healthy_streak_seconds'],79)
        self.assertEqual(x['first_healthy_60_end_second'],101)

    def test_missing_latency_is_not_health(self):
        x=http_window([second(i,p95=None) for i in range(120)],0,120)
        self.assertEqual(x['known_seconds'],0)
        self.assertIsNone(x['median_1s_p95'])
        self.assertIsNone(x['first_healthy_60_end_second'])

    def test_step_boundary_is_half_open(self):
        a=[second(119,p95=300),second(120)]
        self.assertEqual(http_window(a,0,120)['slo_seconds'],1)
        self.assertEqual(http_window(a,120,240)['slo_seconds'],0)

    def test_throughput_ratio_can_exceed_one(self):
        x=http_window([second(0,completed=11,scheduled=10)],0,1)
        self.assertEqual(x['successful_completion_to_scheduled_ratio'],1.1)
        self.assertEqual(x['error_fraction'],0)

    def test_idle_looking_underload_is_not_validated_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'unit-fixture.csv'
            csvsave(path,[dict(second(i,completed=5,scheduled=5),started=5) for i in range(120)])
            self.assertIsNone(rate_verified_window(path,10))
            csvsave(path,[dict(second(i),started=10) for i in range(120)])
            self.assertEqual(rate_verified_window(path,10)['end_second'],60)

    def test_empty_or_replaced_state_cannot_prove_same_processes(self):
        self.assertFalse(compare_states({}, {})['state_evidence_complete'])
        a={'pg':dict(uid='a',restarts=0,running=True)}
        b={'pg':dict(uid='b',restarts=0,running=True)}
        self.assertTrue(compare_states(a,b)['identity_changed'])

    def test_same_pod_uid_does_not_prove_same_container(self):
        before={'pg':dict(uid='pod-a',container_id='container-old',restarts=2,running=True)}
        after={'pg':dict(uid='pod-a',container_id='container-new',restarts=3,running=True)}
        result=compare_states(before,after)
        self.assertTrue(result['identity_changed'])
        self.assertEqual(result['restarts'],1)

    def test_failed_preparation_is_settled_but_not_a_main_observation(self):
        with tempfile.TemporaryDirectory() as d:
            case=Path(d)
            (case/'failure.json').write_text('{}')
            (case/'cleanup-recovery.json').write_text(json.dumps(dict(ok=True)))
            (case/'preparation-failure-assessment.json').write_text(json.dumps(dict(
                main_observation_available=False,preparation_observed_failed=True,
                checks={k:True for k in ('no_main_launch','no_main_data','raw_evidence_preserved','cleanup_complete')})))
            self.assertTrue(verified_preparation_failure(case))
            self.assertTrue(settled(case))
            self.assertFalse(ready(case))
            self.assertFalse(unresolved_failure(case))

    def test_append_verification_preserves_original_byte_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'collector.raw';original=b'original frame\n'
            path.write_bytes(original+b'late frame\n')
            expected=hashlib.sha256(original).hexdigest()
            self.assertEqual(prefix_sha(path,len(original)),expected)
            path.write_bytes(b'X'+original[1:]+b'late frame\n')
            self.assertNotEqual(prefix_sha(path,len(original)),expected)
            with self.assertRaises(AssertionError):prefix_sha(path,path.stat().st_size+1)

    def test_reset_restart_counter_is_unknown_not_zero(self):
        before={'pg':dict(uid='pod-a',container_id='container-old',restarts=4,running=True)}
        after={'pg':dict(uid='pod-a',container_id='container-new',restarts=0,running=True)}
        result=compare_states(before,after)
        self.assertIsNone(result['restarts'])
        self.assertTrue(result['identity_changed'])

    def test_tail_after_load_is_not_recovery_validation(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'unit-fixture.csv'
            csvsave(path,[dict(second(i,errors=int(i==1)),started=10) for i in range(63)])
            self.assertIsNone(rate_verified_window(path,10,duration=60))
            self.assertEqual(rate_verified_window(path,10)['end_second'],62)

if __name__=='__main__':unittest.main()
