import json
from pathlib import Path
import unittest
from stage10_features import histogram,quantile_hist
from stage10_diagnose import BlindMonitor
from stage10_analysis import corr

PLAN=json.loads((Path(__file__).parent/'stage10-plan.json').read_text())
MODEL=dict(noise_scale=[5,5,5,5],gains={'pool':[1,0,0,0],'sql':[0,1,0,1],'tcp':[0,0,1,1]},
           directions={'pool':[1,0,0,0],'sql':[0,2**-.5,0,2**-.5],'tcp':[0,0,2**-.5,2**-.5]},api_gain={'pool':1,'sql':1,'tcp':1})

def frame(i,a=0,s=0,r=0,q=0,api=1,reliable=True):
    return dict(sequence=i,t=i*2,seconds=2,reliable=reliable,values=dict(acquire_ms=a,server_ms=s,rtt_ms=r,roundtrip_ms=q,api_mean_ms=api,api_p95_ms=api))

class TestStage10(unittest.TestCase):
    def test_histogram_and_reset(self):
        text='api_observed_seconds_bucket{le="0.2"} 10\napi_observed_seconds_bucket{le="+Inf"} 10\n'
        h=histogram(text,'api_observed_seconds')
        self.assertAlmostEqual(quantile_hist({'x':{.2:0,float('inf'):0}},{'x':h}),190)
        self.assertIsNone(quantile_hist({'x':{.2:20,float('inf'):20}},{'x':h}))

    def test_independent_causes_same_api_symptom(self):
        for cause,kwargs in [('pool',dict(a=100)),('sql',dict(s=100,q=100)),('tcp',dict(r=100,q=100))]:
            m=BlindMonitor(MODEL,PLAN)
            for i in range(5): m.step(frame(i))
            m.step(frame(5,api=500,**kwargs))
            result=m.step(frame(6,api=500,**kwargs))
            self.assertEqual(result['threshold_cause'],cause)
            self.assertEqual(result['response_cause'],cause)

    def test_invalid_breaks_confirmation(self):
        m=BlindMonitor(MODEL,PLAN)
        for i in range(5): m.step(frame(i))
        m.step(frame(5,s=100,q=100)); m.step(frame(6,reliable=False))
        self.assertEqual(m.step(frame(7,s=100,q=100))['response_cause'],'pending')

    def test_future_cannot_change_past_predictions(self):
        from copy import deepcopy
        a=BlindMonitor(MODEL,PLAN); b=BlindMonitor(MODEL,PLAN)
        prefix=[frame(i) for i in range(5)]+[frame(i,s=i*10,q=i*10) for i in range(5,10)]
        out_a=[deepcopy(a.step(f)) for f in prefix]; out_b=[deepcopy(b.step(f)) for f in prefix]
        for i in range(10,20): b.step(frame(i,r=300,q=300))
        self.assertEqual(out_a,out_b)

    def test_schedule_metadata_cannot_change_blind_answers(self):
        altered=dict(PLAN,seed=999,amplitudes_ms=[9999],scenarios=['invented'],pulse_seconds=999,baseline_seconds=999,recovery_seconds=999)
        a=BlindMonitor(MODEL,PLAN); b=BlindMonitor(MODEL,altered)
        frames=[frame(i) for i in range(5)]+[frame(i,s=i*10,q=i*10) for i in range(5,15)]
        self.assertEqual([a.step(f) for f in frames],[b.step(f) for f in frames])

    def test_constant_correlation_is_undefined(self):
        self.assertIsNone(corr([1]*5,[1,2,3,4,5]))

    def test_recovery_requires_adjacent_valid_windows(self):
        from tempfile import TemporaryDirectory
        from stage10_analysis import describe_case
        with TemporaryDirectory() as temporary:
            path=Path(temporary)
            (path/'assignment.json').write_text(json.dumps(dict(split='test',scenario='pool',repeat=0)))
            events=[dict(event='apply',pulse=0,amplitude_ms=50,applied=2),dict(event='remove',pulse=0,started=10,completed=10)]
            (path/'interventions.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            data=[frame(1)]+[frame(i,a=50) for i in range(2,6)]+[frame(6),frame(7,reliable=False),frame(8),frame(9)]
            (path/'measurements.jsonl').write_text(''.join(json.dumps(f)+'\n' for f in data))
            effects,_=describe_case(path,dict(PLAN,baseline_windows=1),MODEL)
            acquired=next(e for e in effects if e['metric']=='acquire_ms')
            self.assertEqual(acquired['relaxation_seconds'],8)

    def test_autocorrelation_does_not_bridge_missing_windows(self):
        from tempfile import TemporaryDirectory
        from stage10_analysis import describe_case
        with TemporaryDirectory() as temporary:
            path=Path(temporary)
            (path/'assignment.json').write_text(json.dumps(dict(split='test',scenario='pool',repeat=0)))
            events=[dict(event='apply',pulse=0,amplitude_ms=50,applied=0),dict(event='remove',pulse=0,started=40,completed=40)]
            (path/'interventions.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            data=[frame(1)]+[frame(i,a=i*3) for i in (12,13,15,16,18,19)]
            (path/'measurements.jsonl').write_text(''.join(json.dumps(f)+'\n' for f in data))
            effects,_=describe_case(path,dict(PLAN,baseline_windows=1),MODEL)
            self.assertTrue(all(e['acf_lag1'] is None for e in effects))

    def test_isolated_latency_spike_does_not_hide_false_alarm(self):
        from tempfile import TemporaryDirectory
        from datetime import datetime,timezone,timedelta
        from stage10_scoring import prediction_score
        with TemporaryDirectory() as temporary:
            path=Path(temporary)
            def stamp(t): return (datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(seconds=t)).isoformat()
            def lines(name,values): (path/name).write_text(''.join(json.dumps(v)+'\n' for v in values))
            lines('measurements.jsonl',[dict(t=i,seconds=1,reliable=True) for i in range(1,17)])
            lines('raw.jsonl',[dict(observed_at=stamp(i),monotonic=i,scrape_seconds=0) for i in range(17)])
            lines('requests.jsonl',[dict(completed_utc=stamp(i+.5),elapsed_seconds=i+.5,status=200,latency_ms=300 if i==2 else 1,response_body=json.dumps({'send_monotonic_ns':int((i+.5-.0005)*1e9)})) for i in range(16)])
            requests=[json.loads(line) for line in (path/'requests.jsonl').read_text().splitlines()]
            lines('wrapped-requests.jsonl',[dict(kind='clock_start',clock='CLOCK_MONOTONIC',earliest_start_ns=0,driver_sha256='test')]+[dict(kind='request',received_monotonic_ns=int(r['elapsed_seconds']*1e9),line=json.dumps(r)) for r in requests])
            lines('predictions.jsonl',[dict(emitted_t=2.5,threshold_alarm=False,response_alarm=True),dict(emitted_t=3.5,threshold_alarm=False,response_alarm=False)])
            for name in ('clock.json','clock-end.json'): (path/name).write_text(json.dumps(dict(node_minus_sampler_seconds=0,uncertainty_seconds=0)))
            (path/'assignment.json').write_text(json.dumps(dict(scenario='control',split='test',repeat=0)))
            scores,_=prediction_score(path,PLAN); result=next(s for s in scores if s['method']=='response')
            self.assertEqual(result['onsets'],0)
            self.assertEqual(result['reactive_alarms'],0)
            self.assertEqual(result['false_early_alarms'],1)
            lines('measurements.jsonl',[dict(t=i,seconds=1,reliable=i!=7) for i in range(1,17)])
            scores,_=prediction_score(path,PLAN); result=next(s for s in scores if s['method']=='response')
            self.assertEqual(result['false_early_alarms'],0)
            self.assertEqual(result['unscored_alarms'],1)

    def test_monotonic_anchor_ignores_wall_clock_jumps(self):
        from stage10_analysis import monotonic_origin
        records=[dict(kind='clock_start',clock='CLOCK_MONOTONIC',earliest_start_ns=int(99.9995*1e9),driver_sha256='test')]+[dict(kind='request',received_monotonic_ns=int((100+i+.0005)*1e9),line=json.dumps(dict(elapsed_seconds=i,completed_utc='untrusted'))) for i in range(1,20)]
        anchor=monotonic_origin(records)
        self.assertAlmostEqual(anchor['origin'],100)
        self.assertLess(anchor['uncertainty'],.001)
        records[-1]['received_monotonic_ns']=0
        with self.assertRaises(ValueError): monotonic_origin(records)

if __name__=='__main__': unittest.main()
