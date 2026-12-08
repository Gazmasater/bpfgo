import copy
import json
from pathlib import Path
import unittest
from overload import Monitor

T=json.loads((Path(__file__).parent/'overload-plan.json').read_text())['thresholds']
def frame(seq=1):
    p=dict(uid='a',dependency_uid='db',node_uid='node',direction='outbound:5432',tcp_samples=100,tcp_attempts=100,tcp_ms=.1,tcp_error_fraction=0,pool_wait_per_request=0,acquire_seconds=.001,sql_seconds=.001,api_failures=0)
    return dict(sequence=seq,observed_at='now',reliable=True,pods=[p,dict(p,uid='b')],pg_cpu_cores=.1,pg_throttled_fraction=0,pg_connection_fraction=.2,details={'raw':seq})

class OverloadTests(unittest.TestCase):
    def test_http_outcome_cannot_leak_into_warning(self):
        a,b=Monitor(T),Monitor(T)
        for seq in range(1,6):
            f=frame(seq); changed=copy.deepcopy(f)
            for p in changed['pods']: p['api_failures']=10000
            self.assertEqual(a.step(f)['warning'],b.step(changed)['warning'])

    def test_wait_is_not_network_and_controls_survive(self):
        m=Monitor(T); f=frame()
        for p in f['pods']: p['pool_wait_per_request']=.2; p['acquire_seconds']=.3
        self.assertFalse(m.step(f)['warning'])
        f['sequence']=2; r=m.step(f)
        self.assertEqual(r['reasons'],['pool_queue']); self.assertEqual(len(r['individual']),2)
        self.assertEqual({x['kind'] for x in r['shared_candidates']},{'database','node','direction'})
        self.assertEqual(len(r['details']),2)
        for seq in range(3,6): r=m.step(frame(seq))
        self.assertFalse(r['details']); self.assertEqual(len(r['individual']),2)

    def test_gap_and_missing_evidence_break_confirmation(self):
        m=Monitor(T); f=frame(); f['pg_cpu_cores']=1; f['pg_throttled_fraction']=.8
        m.step(f); f['sequence']=3; self.assertFalse(m.step(f)['warning'])
        f['sequence']=4; f['reliable']=False; self.assertFalse(m.step(f)['warning'])
        f['sequence']=5; f['reliable']=True; self.assertFalse(m.step(f)['warning'])
        f['sequence']=6; self.assertTrue(m.step(f)['warning'])

    def test_sql_and_connect_have_distinct_evidence(self):
        for kind in ('sql_roundtrip','tcp_connect'):
            with self.subTest(kind=kind):
                m=Monitor(T)
                for seq in (1,2):
                    f=frame(seq)
                    for p in f['pods']:
                        if kind=='sql_roundtrip':
                            # A warmed pool may have no new TCP connect observations.
                            p['tcp_samples']=0; p['tcp_attempts']=0; p['tcp_ms']=None
                            p['sql_seconds']=.2
                        else:
                            p['tcp_ms']=100; p['acquire_seconds']=.3
                    r=m.step(f)
                self.assertEqual(r['reasons'],[kind])

    def test_shared_candidates_respect_dependency_identity(self):
        f=frame(); f['pods'].append(dict(f['pods'][0],uid='healthy'))
        f['pods'][0]['pool_wait_per_request']=.2
        f['pods'][1].update(pool_wait_per_request=.2,dependency_uid='other-db',node_uid='other-node')
        r=Monitor(T).step(f)
        self.assertEqual([x['kind'] for x in r['shared_candidates']],['direction'])
        self.assertEqual(r['shared_candidates'][0]['pods'],['a','b'])
        self.assertEqual(r['individual'][2]['uid'],'healthy')
