import unittest
from overload_long_report import outcome,warning_bounds,validate_completed

class ForecastTests(unittest.TestCase):
    def test_interrupted_control_requires_explicit_supplemental_analysis(self):
        plan=dict(stage='8-negative-control',repeats=3,max_idle_variants=[0])
        completed=['repeat-2-idle-0','repeat-1-idle-0']
        with self.assertRaisesRegex(AssertionError,'incomplete series'):
            validate_completed(plan,completed)
        validate_completed(plan,completed,allow_incomplete=True)
        with self.assertRaisesRegex(AssertionError,'duplicate'):
            validate_completed(plan,completed+[completed[0]])
        with self.assertRaisesRegex(AssertionError,'only interrupted controls'):
            validate_completed(dict(plan,stage=8),completed,allow_incomplete=True)

    def test_forecast_window_and_censoring(self):
        self.assertEqual(outcome(10,11,20,180,5,60),'useful')
        self.assertEqual(outcome(61,62,20,180,5,60),'false_for_horizon')
        self.assertEqual(outcome(1,2,20,180,5,60),'insufficient_lead')
        self.assertEqual(outcome(-3,-2,20,180,5,60),'after_failure')
        self.assertEqual(outcome(4.9,5.1,20,180,5,60),'clock_boundary_ambiguous')
        self.assertEqual(outcome(None,None,100,180,5,60),'false_for_horizon')
        self.assertEqual(outcome(None,None,130,180,5,60),'right_censored')

    def test_clock_jump_does_not_inflate_lead(self):
        records=[dict(completed_utc='2026-01-01T00:00:10Z',elapsed_seconds=10),
                 dict(completed_utc='2026-01-01T00:00:21Z',elapsed_seconds=11)]
        import datetime as dt
        t=dt.datetime(2026,1,1,0,0,15,tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(warning_bounds(t,records,0,.01),(10,11))
