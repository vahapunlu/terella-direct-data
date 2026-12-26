import unittest
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock

import numpy as np

from annual_normals import calendar, BudgetExpired
from cams_queue import select_job, download, DATASET, Deferred
from era5_arco import corners, Arco, advance_calendar, kelvin
from refresh_climate_support import SampleStore, YEARS, normal_days, build_normal


class Archive(unittest.TestCase):
    def test_seam_poles_and_temperature(self):
        self.assertEqual(list(corners({'lat': 90, 'lon': 180})), [(720, 0, 1)])
        self.assertEqual(list(corners({'lat': -90, 'lon': 179.875})),
                         [(0, 1439, .5), (0, 0, .5)])
        with self.assertRaises(ValueError):
            kelvin(np.array([270., np.nan]))

    def test_daily_includes_all_hours(self):
        a = Arco.__new__(Arco)
        a.chunk = (1, 721, 1024)
        a.check_range = Mock()
        a.read = Mock(side_effect=lambda field, h, i, j: np.broadcast_to(
            273.15 + h + 2*j, a.chunk))
        daily = a.daily(date(1940, 1, 1), [{'lat': 0, 'lon': 179.875}])
        self.assertAlmostEqual(daily[0], 12.5)
        self.assertEqual(a.read.call_count, 48)
        a.hours = 23
        with self.assertRaises(ValueError):
            Arco.check_range(a, 0, 24)

    def test_geo_matches_estimator_resumes_and_rejects_mismatch(self):
        store = SampleStore.__new__(SampleStore)
        store.manifest = {'sites': [{'lat': 12}, {'lat': 10}], 'siteKey': 'test'}
        store.path = Path('unused')
        plan = list(calendar(date(2026, 12, 26), YEARS, normal_days))
        days = sorted({d for _, group in plan for d in group})
        series = np.arange(len(days)) % 30
        store.value = {'era5': {str(d): [i % 30] * 2 for i, d in enumerate(days[:220])}}
        archive = Mock()
        archive.history.side_effect = [series, BudgetExpired(), series+1, series]
        with self.assertRaises(BudgetExpired):
            advance_calendar(store, plan, YEARS, Mock(), archive)
        self.assertEqual(len(store.value['arcoProgress']['sites']), 1)
        with self.assertRaises(ValueError):
            advance_calendar(store, plan, YEARS, Mock(), archive)
        self.assertNotIn('normalCalendar', store.value)
        annual = advance_calendar(store, plan, YEARS, Mock(), archive)
        self.assertEqual(len(annual), 366)
        for key in ['12-31', '01-01', '02-29', '12-26']:
            expected = build_normal(date.fromisoformat('2024-'+key), store.manifest,
                lambda group: np.array([[series[(d-days[0]).days]]*2 for d in group]))
            np.testing.assert_allclose(annual[key], expected['meansC'], atol=1e-6)
        self.assertEqual(advance_calendar(store, plan[::-1], YEARS, Mock(), archive), annual)
        self.assertEqual(archive.history.call_count, 4)


class Queue(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.api = Mock()
        self.job = self.api.get_remote.return_value
        self.job.collection_id = DATASET
        self.job.request = {'day': 'today'}

    def test_resume_and_skip_other_requests(self):
        self.api.get_jobs.return_value.request_ids = ['active']
        self.job.status = 'accepted'
        with self.assertRaisesRegex(Deferred, 'pending'):
            download(self.api, self.job.request, 'unused', self.now, seconds=0)
        with self.assertRaisesRegex(Deferred, 'pending'):
            select_job(self.api, {}, self.now)
        self.api.submit.assert_not_called()

    def test_reuse_completed_and_backoff(self):
        self.api.get_jobs.side_effect = lambda status, **_: Mock(
            request_ids=['a'] if status in ('successful', 'rejected') else [])
        self.assertIs(select_job(self.api, self.job.request, self.now), self.job)
        self.job.created_at = self.now - timedelta(hours=3)
        with self.assertRaisesRegex(Deferred, 'backoff'):
            select_job(self.api, {}, self.now)
        self.api.submit.assert_not_called()

    def test_submit_once_under_pressure(self):
        self.api.get_jobs.return_value.request_ids = []
        submitted = self.api.submit.return_value
        submitted.status = 'rejected'
        submitted.get_results.side_effect = ValueError('Maximum number queued requests for this dataset')
        with self.assertRaisesRegex(Deferred, 'queue-full'):
            download(self.api, {}, 'unused', self.now)
        self.api.submit.assert_called_once_with(DATASET, {})
