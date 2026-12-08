import json,tempfile,unittest
from pathlib import Path
from stage11_partial import preserve
from stage11_http_response import windows

class PartialTests(unittest.TestCase):
    def test_tail_kept_and_unknown_future_censored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source';source.mkdir();target=root/'target'
            job=dict(split='test',scenario='load',duration_seconds=8)
            (source/'assignment.json').write_text(json.dumps(job))
            lines=[]
            for elapsed in (1.,2.,3.8,4.2):
                r=dict(elapsed_seconds=elapsed,status=200,latency_ms=100.)
                lines.append(json.dumps(dict(kind='request',line=json.dumps(r)))+'\n')
            original=(''.join(lines)+'{"kind":"request","line":"unfinished').encode()
            path=source/'wrapped-requests.partial.jsonl';path.write_bytes(original)
            result=preserve(source,target,job)
            self.assertEqual(path.read_bytes(),original)
            self.assertEqual(result['complete_request_records'],4)
            self.assertEqual(result['truth_known_through_seconds'],3)
            observed=windows(target)
            self.assertEqual(observed[0]['p95_ms'],100.)
            self.assertTrue(all(w['p95_ms'] is None for w in observed if w['end']>3))
            self.assertEqual(observed[3]['count'],1)  # Partial-bin count retained, not used as truth.
    def test_interior_corruption_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source';source.mkdir()
            job=dict(split='test');(source/'assignment.json').write_text(json.dumps(job))
            (source/'wrapped-requests.partial.jsonl').write_text('invalid\n{"kind":"anchor"}\n')
            with self.assertRaises(AssertionError):preserve(source,root/'target',job)

if __name__=='__main__':unittest.main()
