import unittest
import json
import tempfile
from pathlib import Path
from collections import Counter
from analyze_faults import analyze, confusion, metrics, prediction


class ScoringTests(unittest.TestCase):
    def test_false_negative_and_false_positive_are_not_accuracy(self):
        counts = Counter()
        for truth, predicted in [(True, True), (True, False), (False, True), (False, False)]:
            confusion(truth, predicted, counts)
        result = metrics(counts)
        self.assertEqual([result[k] for k in ("tp", "fp", "fn", "tn")], [1, 1, 1, 1])
        self.assertEqual(result["accuracy"], .5)
        self.assertEqual(result["recall"], .5)

    def test_common_alarm_marks_all_members_but_peer_only_does_not(self):
        report = {"reliable": True, "groups": [{"dependency_orbits": [{
            "direction": "outbound", "service": {"name": "postgres"},
            "members": [{"pod_uid": p} for p in ("a", "b", "c")],
            "comparisons": [{"metric": m, "state": "normal", "values": []} for m in ("error_ratio", "attempt_rate")],
            "common_mode": [{"state": "anomalous"}]}]}]}
        p = prediction(report)
        self.assertEqual(p["affected"], {"a", "b", "c"})
        self.assertEqual(p["peer"], set())
        self.assertTrue(p["covered"])
        report["reliable"] = False
        p = prediction(report)
        self.assertFalse(p["covered"])
        self.assertEqual(p["affected"], set())

    def test_unreliable_windows_remain_in_denominator(self):
        good = {"reliable": True, "window_sequence": 2, "groups": [{"dependency_orbits": [{
            "direction": "outbound", "service": {"name": "postgres"},
            "members": [{"pod_uid": p} for p in ("a", "b", "c")],
            "comparisons": [{"metric": m, "state": "normal", "values": []} for m in ("error_ratio", "attempt_rate")],
            "common_mode": []}]}]}
        rows = [
            dict(scored=True, phase="fault", trial="delay_one-1", affected=["a"], common_expected=False,
                 elapsed=30, report={"reliable": False, "window_sequence": 1, "groups": []}),
            dict(scored=True, phase="normal", trial="initial", affected=[], common_expected=False, elapsed=40, report=good),
            dict(scored=False, phase="fault", trial="delay_one-2", affected=["b"], common_expected=False,
                 elapsed=50, report={"reliable": False, "window_sequence": 3, "groups": []})]
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            (directory/"windows.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
            (directory/"targets.json").write_text(json.dumps([{"pod_uid": p} for p in ("a", "b", "c")]))
            (directory/"trials.json").write_text("[]")
            (directory/"plan.json").write_text(json.dumps(dict(repetitions=3, normal_score_offsets=[2, 3], fault_score_offsets=[3, 4, 5], recovery_score_offsets=[3, 4])))
            result = analyze(directory)
        self.assertEqual(result["pods"]["decisions"], 6)
        self.assertEqual(result["pods"]["fn"], 1)
        self.assertEqual(result["pods"]["tn"], 5)
        self.assertEqual(result["covered_windows"], 1)
        self.assertEqual(result["abstained_windows"], 1)
        self.assertEqual(result["all_windows_including_transitions"]["fn"], 2)
        self.assertEqual(result["all_windows_including_transitions"]["decisions"], 9)
        self.assertFalse(result["complete"])


if __name__ == "__main__":
    unittest.main()
