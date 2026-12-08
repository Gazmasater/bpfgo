import unittest
from compare import expand,graph,matrix,score

class ComparisonTests(unittest.TestCase):
    def test_confusion_counts_and_no_localization_claim_for_service(self):
        self.assertEqual(matrix([(True,False),(False,True)])['accuracy'],0)
        d=dict(graph=dict(pods=[{}, {}, {}]),frames=[dict(scored=True,affected=[0],common=False,phase='fault',trial='x',elapsed=20,fault_start=0)])
        p=[dict(service_alert=True,common_alert=False,reliable=True,missing=[],affected=[])]
        result=score(d,p,'service')
        self.assertIsNone(result['pod_windows'])
        self.assertIsNone(result['trials']['x']['localized'])
        self.assertEqual(result['missed_trials'],0)
        p[0]['service_alert']=False;p[0]['reliable']=False;p[0]['missing']=[0,1,2]
        result=score(d,p,'orbits')
        self.assertEqual(result['missed_trials'],1)
        self.assertEqual(result['pod_windows']['fn'],1)
        self.assertEqual(result['covered_scored_windows'],0)

    def test_expansion_preserves_local_recovery_identity(self):
        pods=[dict(uid=str(i),name=str(i),color='same',service='pg') for i in range(3)]
        normal=dict(attempts=50,established=50,errors=0,duration_sum_seconds=.005)
        slow=dict(normal,duration_sum_seconds=4)
        d=dict(graph=graph(pods),source='live',min_samples=20,frames=[
            dict(phase='fault',trial='one',affected=[1],common=False,window=dict(counts=[normal,slow,normal])),
            dict(phase='recovery',trial='one',affected=[],common=False,window=dict(counts=[normal,slow,normal]))])
        out=expand(d,100)
        for f in out['frames']:
            self.assertEqual([i for i,c in enumerate(f['window']['counts']) if c['duration_sum_seconds']==4],[1])
        self.assertEqual(out['frames'][1]['affected'],[])
        self.assertEqual(len(d['graph']['pods']),3)

if __name__=='__main__':unittest.main()
