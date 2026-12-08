import copy,unittest
from stage11_model import Forecast

MODEL=dict(capacity_rps=1000,pool_connections=120,slo_ms=200,history_seconds=16,
 minimum_history_seconds=10,horizons=[10,20,30],confirmation_windows=2,
 response=[dict(load=500,gain_p95_per_rps=.1,tau_seconds=2),dict(load=950,gain_p95_per_rps=2,tau_seconds=5)],gain_sql=1,gain_tcp=1)
def frames():
    return [dict(t=i+1.,sequence=i+1,reliable=True,seconds=1,requests=500+5*i,
        values=dict(api_p95_ms=20+i*2,server_ms=1+i*.01,rtt_ms=1,roundtrip_ms=2)) for i in range(35)]

class Causality(unittest.TestCase):
    def test_prefix_and_metadata_independence(self):
        data=frames();m=Forecast(MODEL);full=[m.step(f) for f in data]
        for n in range(1,len(data)+1):
            model=Forecast(MODEL);changed=copy.deepcopy(data[:n])
            for f in changed:f.update(scenario='future catastrophe',next_force=1e100,heldout_outcome=True)
            self.assertEqual(full[:n],[model.step(f) for f in changed])
        poisoned=copy.deepcopy(data);poisoned[-1]['values']['api_p95_ms']=1e10
        model=Forecast(MODEL);output=[model.step(f) for f in poisoned]
        self.assertEqual(full[:-1],output[:-1])
    def test_missing_data_resets_history(self):
        data=frames();m=Forecast(MODEL)
        for f in data[:20]:m.step(f)
        f=copy.deepcopy(data[20]);f['reliable']=False
        self.assertEqual(m.step(f)['alarms'],{})
        p=m.step(data[21]);self.assertFalse(p['alarms']['trend_20'])
    def test_clock_must_increase(self):
        m=Forecast(MODEL);m.step(frames()[0])
        with self.assertRaises(ValueError):m.step(frames()[0])
    def test_future_sql_capacity_is_bounded(self):
        data=frames()
        for f in data:f['values']['roundtrip_ms']=300
        m=Forecast(MODEL);out=[m.step(f) for f in data]
        self.assertTrue(out[-1]['alarms']['queue_20'])
    def test_api_baseline_still_works_when_sql_telemetry_is_missing(self):
        data=frames();m=Forecast(MODEL)
        for f in data:
            f.update(reliable=False,app_reliable=True,queue_reliable=False)
            f['values'].update(api_p95_ms=300,server_ms=None,roundtrip_ms=None)
        out=[m.step(f) for f in data]
        self.assertTrue(out[1]['alarms']['threshold_20'])
        self.assertTrue(out[-1]['alarms']['trend_20'])
        self.assertFalse(out[-1]['alarms']['response_20'])
        self.assertIsNone(out[-1]['forecasts']['queue_20'])

class Scoring(unittest.TestCase):
    def test_useful_late_reactive_false_and_censored_are_distinct(self):
        from stage11_eval import evaluate
        truth=[dict(start=i,end=i+1,p95_ms=300 if 50<=i<60 else 20) for i in range(100)]
        ps=[]
        for t in (5,6,30,31,45,46,52,53,90,91):
            ps.append(dict(emitted_relative=t,alarms={'response_20':t in (5,30,45,52,90)}))
        result,alarms,events=evaluate(ps,truth)
        r=next(r for r in result if r['method']=='response' and r['horizon']==20)
        self.assertEqual((r['events'],r['detected'],r['useful'],r['late'],r['reactive'],r['false'],r['censored']),(1,1,1,1,1,1,1))
        self.assertEqual(r['lead_seconds'],[20])
    def test_monitor_unavailability_is_a_miss_when_truth_is_known(self):
        from stage11_eval import evaluate
        truth=[dict(start=i,end=i+1,p95_ms=300 if 50<=i<60 else 20) for i in range(100)]
        result,_,_=evaluate([dict(emitted_relative=i,alarms={}) for i in range(100)],truth)
        self.assertTrue(all(r['events']==1 and r['detected']==0 for r in result))
    def test_unknown_future_censors_false_alarm(self):
        from stage11_eval import evaluate
        truth=[dict(start=i,end=i+1,p95_ms=None if i==40 else 20) for i in range(100)]
        result,_,_=evaluate([dict(emitted_relative=30,alarms={'trend_20':True})],truth)
        r=next(r for r in result if r['method']=='trend' and r['horizon']==20)
        self.assertEqual((r['false'],r['censored']),(0,1))

class Mathematics(unittest.TestCase):
    def test_erlang_c_single_server_known_tail(self):
        import math
        from stage11_model import pool_wait_p95_ms
        # M/M/1: rho=.5, service=1s, waiting survival=.5 exp(-.5 t).
        expected=1000*math.log(.5/.05)/.5
        self.assertAlmostEqual(pool_wait_p95_ms(.5,1000,pods=1,connections=1),expected)
        self.assertEqual(pool_wait_p95_ms(0,1000,pods=1,connections=1),0)
        self.assertGreater(pool_wait_p95_ms(1,1000,pods=1,connections=1),1e5)
    def test_relaxation_recovers_known_decay_and_interval(self):
        import json,math,tempfile
        from pathlib import Path
        from stage11_response import describe,KEYS
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);origin=100.
            a=dict(split='calibration',scenario='pulse',fraction=.5,base_rps=10,duration_seconds=60,
                pulses=[dict(on=30,off=38,end=60,fraction=.2)])
            (p/'assignment.json').write_text(json.dumps(a));(p/'clock-anchor-baseline.json').write_text(json.dumps(dict(origin=origin)))
            frames=[]
            for i in range(1,61):
                y=10 if i<=30 else 30 if i<=38 else 10+20*math.exp(-(i-38)/3)
                frames.append(dict(t=origin+i,seconds=1,sequence=i,reliable=True,arrival_rps=12 if 30<i<=38 else 10,values={k:y for k in KEYS}))
            (p/'measurements.jsonl').write_text(''.join(json.dumps(f)+'\n' for f in frames))
            with (p/'requests.jsonl').open('w') as f:
                for i in range(60):
                    n=12 if 30<=i<38 else 10
                    for j in range(n):
                        t=i+(j+.1)/n
                        f.write(json.dumps(dict(started_elapsed_seconds=t,scheduled_elapsed_seconds=t,elapsed_seconds=t+.001,latency_ms=1,status=200))+'\n')
            effects,_,_=describe(p);r=next(r for r in effects if r['metric']=='api_p95_ms')
            self.assertAlmostEqual(r['susceptibility'],10)
            self.assertAlmostEqual(r['tau_seconds'],3)
            self.assertEqual((r['return_lower_seconds'],r['return_upper_seconds'],r['confirmation_seconds']),(6,7,8))
class ContainerTransport(unittest.TestCase):
    def test_retargets_restarted_container_in_same_pod(self):
        import json,tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from stage11 import StabilityExperiment,ResponseExperiment
        with tempfile.TemporaryDirectory() as tmp:
            run=StabilityExperiment.__new__(StabilityExperiment)
            run.stage_plan={'direct_transport':True};run.pg_container='old';run.pg_pod_uid='owned';run.output=Path(tmp)
            run.node=Mock(side_effect=[RuntimeError('container exited'),'measured'])
            state=dict(metadata=dict(uid='owned'),status=dict(containerStatuses=[dict(name='postgres',containerID='containerd://new',restartCount=1,state=dict(running={"startedAt":"now"}))]))
            with patch.object(ResponseExperiment,'kube',return_value=json.dumps(state)):
                self.assertEqual(run.kube('exec','postgres-0','--','psql','query'),'measured')
            self.assertEqual(run.pg_container,'new')
            self.assertEqual(run.node.call_args.args,('crictl','exec','new','psql','query'))
            self.assertTrue(json.loads((run.output/'transport-container-refresh.jsonl').read_text())['query_recovered'])
    def test_does_not_retarget_a_replaced_pod(self):
        import json,tempfile
        from pathlib import Path
        from unittest.mock import Mock,patch
        from stage11 import StabilityExperiment,ResponseExperiment
        with tempfile.TemporaryDirectory() as tmp:
            run=StabilityExperiment.__new__(StabilityExperiment)
            run.stage_plan={'direct_transport':True};run.pg_container='old';run.pg_pod_uid='owned';run.output=Path(tmp)
            run.node=Mock(side_effect=RuntimeError('container exited'))
            with patch.object(ResponseExperiment,'kube',return_value=json.dumps(dict(metadata=dict(uid='another')))):
                with self.assertRaisesRegex(RuntimeError,'unexpected PostgreSQL Pod replacement'):run.kube('exec','postgres-0','--','psql','query')
            self.assertEqual(run.pg_container,'old');self.assertEqual(run.node.call_count,1)
if __name__=='__main__':unittest.main()
