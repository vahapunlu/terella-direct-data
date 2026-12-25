import unittest
from datetime import date
import numpy as np
from annual_normals import calendar, missing_batches, compile_calendar, budget, BudgetExpired
from refresh_climate_support import YEARS, normal_days, build_normal, SampleStore


class CalendarTest(unittest.TestCase):
    def test_every_window_and_resume(self):
        plan = list(calendar(date(2026, 12, 25), YEARS, normal_days))
        self.assertEqual(plan[0][0], '12-25')
        self.assertEqual(len(dict(plan)), 366)
        batches = missing_batches(plan, {})
        self.assertTrue(all(len(batch) <= 31 for batch in batches))
        rows = {str(d): [d.day + d.month / 100] for batch in batches for d in batch}
        store = SampleStore.__new__(SampleStore)
        store.value = {'era5': rows}
        store.manifest = {'sites': [{}], 'siteKey': 'test'}
        full = compile_calendar(plan, store)
        self.assertEqual(len(full), 366)
        for day in ['02-29', '01-01', '12-31', '12-25']:
            old = build_normal(date.fromisoformat('2024-'+day), store.manifest,
                               lambda days: np.array([rows[str(d)] for d in days]))
            self.assertAlmostEqual(full[day][0], old['meansC'][0], places=5)
        del rows['2005-12-27']
        self.assertNotIn('01-01', compile_calendar(plan, store))
        self.assertEqual(missing_batches(plan, rows), [[date(2005, 12, 27)]])

    def test_timeout_clears_alarm(self):
        import signal
        previous = signal.getsignal(signal.SIGALRM)
        with self.assertRaises(BudgetExpired):
            with budget(30):
                signal.raise_signal(signal.SIGALRM)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.alarm(0), 0)
