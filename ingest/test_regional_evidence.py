from datetime import date
import unittest

from refresh_climate_support import calibration_days, normal_record
from refresh_temperature import evidence


class RegionalEvidence(unittest.TestCase):
    def setUp(self):
        day = self.day = date(2027, 1, 4)
        self.manifest = {'siteKey': 'demo', 'sites': [{'iso3':'AAA'}, {'iso3':'BBB'}]}
        self.normal = normal_record(day, self.manifest, [10, -2], 'hourly')
        fit, check = calibration_days(day)
        self.cache = {'schema': 1, 'siteKey': 'demo',
                      'era5': {str(d): [1, 3] for d in fit + check},
                      'gfs': {str(d): [0, 5] for d in fit + check}}

    def build(self):
        return evidence(self.day, self.manifest, self.cache, self.normal)

    def test_order_direction_and_dates(self):
        rows = self.build()['pairs']
        self.assertEqual(len(rows), 17)
        self.assertEqual(rows[0]['day'], '2026-12-12')
        self.assertEqual(rows[-1], {'day':'2026-12-28', 'era5MinusGfsC':[1, -2]})

    def test_wrong_window(self):
        self.normal['builtFor'] = '2027-01-03'
        self.assertRaises(ValueError, self.build)

    def test_wrong_sites(self):
        self.cache['siteKey'] = 'other'
        self.assertRaises(ValueError, self.build)

    def test_bad_reference(self):
        self.normal['source']['years'] = [2020]*20
        self.assertRaises(ValueError, self.build)

    def test_incomplete_pairs(self):
        for row in [[1], [None, 3], [1, 100], [True, 2], [1, float('nan')]]:
            self.cache['era5']['2026-12-21'] = row
            self.assertRaises(ValueError, self.build)
        del self.cache['era5']['2026-12-21']
        self.assertRaises(KeyError, self.build)
