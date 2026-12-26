"""Read Copernicus ERA5 hourly t2m directly, without submitting CDS jobs.

Only the two official ECMWF stores are trusted. No redirects, signed URLs,
request logs, interpolation across missing hours or changes of baseline.
"""
from datetime import date
from functools import lru_cache
import time

import numcodecs
import numpy as np
import requests

from credentials import read_key

EPOCH = date(1940, 1, 1)
BASE = 'https://arco.datastores.ecmwf.int/cadl-arco-{}-002/arco/reanalysis_era5_single_levels/sfc/{}Chunked.zarr/'


def corners(site):
    # ARCO uses south-to-north, -180..179.75 (unlike daily NetCDF).
    y, x = (site['lat'] + 90) * 4, ((site['lon'] + 180) % 360) * 4
    if not 0 <= y <= 720:
        raise ValueError('Latitude outside ERA5 grid')
    for i, wy in [(int(y), 1 - y % 1), (int(y) + 1, y % 1)]:
        for j, wx in [(int(x), 1 - x % 1), ((int(x) + 1) % 1440, x % 1)]:
            if wx * wy:
                yield i, j, wx * wy


def kelvin(values):
    if not np.isfinite(values).all() or values.min() < 150 or values.max() > 350:
        raise ValueError('Missing or implausible ERA5 temperature')
    return values.astype(float)


class Arco:
    def __init__(self, kind):
        if kind not in ('time', 'geo'):
            raise ValueError('Unexpected archive')
        self.url = BASE.format(kind, kind)
        self.session = requests.Session()
        self.session.headers.update({'Authorization': 'Bearer ' + read_key('cds')})
        self.meta = self.get('.zmetadata').json()['metadata']
        a = self.meta['t2m/.zattrs']
        b = self.meta['t2m/.zarray']
        self.chunk = tuple(b['chunks'])
        self.hours = b['shape'][0]
        if (a['units'] != 'K' or a['GRIB_paramId'] != 167
                or a['_ARRAY_DIMENSIONS'] != ['time', 'latitude', 'longitude']
                or b['shape'][1:] != [721, 1440] or b['dtype'] != '<f4'
                or self.chunk != ((1, 721, 1024) if kind == 'time' else (67584, 4, 4))
                or self.meta['time/.zattrs']['units'] != 'seconds since 1970-01-01'
                or self.meta['time/.zarray']['shape'] != [self.hours]
                or not np.array_equal(self.read('latitude', 0), np.arange(-90, 90.01, .25))
                or not np.array_equal(self.read('longitude', 0), np.arange(-180, 180, .25))):
            raise ValueError('Unknown ERA5 coordinates or parameter')

    def get(self, path):
        for attempt in range(3):
            try:
                r = self.session.get(self.url + path, allow_redirects=False, timeout=(10, 45))
                if r.status_code == 200:
                    return r
                if r.status_code not in (502, 503, 504):
                    raise ValueError('Archive HTTP status %d' % r.status_code)
            except (requests.Timeout, requests.ConnectionError):
                pass
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
        raise RuntimeError('Archive unavailable')

    def read(self, field, *index):
        info = self.meta[field + '/.zarray']
        if (info['compressor']['id'] != 'blosc' or info['order'] != 'C'
                or info['filters'] or info['zarr_format'] != 2):
            raise ValueError('Unsupported ERA5 encoding')
        blob = self.get(field + '/' + '.'.join(map(str, index))).content
        out = np.empty(info['chunks'], dtype=info['dtype'])
        numcodecs.Blosc().decode(blob, out=out)
        return out

    @lru_cache(maxsize=12)
    def check_clock(self, part):
        size, = self.meta['time/.zarray']['chunks']
        start = part * size
        end = min(self.hours, start + size)
        expected = (EPOCH - date(1970, 1, 1)).days * 86400 + np.arange(start, end) * 3600
        if not np.array_equal(self.read('time', part)[:end-start], expected):
            raise ValueError('Discontinuous ERA5 time')

    def check_range(self, start, end):
        if not 0 <= start < end <= self.hours:
            raise ValueError('ERA5 period not yet available')
        size, = self.meta['time/.zarray']['chunks']
        for part in range(start // size, (end - 1) // size + 1):
            self.check_clock(part)

    def daily(self, day, sites):
        start = (day - EPOCH).days * 24
        self.check_range(start, start + 24)
        if self.chunk[0] != 1:
            raise ValueError('Use hourly store for daily sampling')
        points = [(n, i, j, w) for n, site in enumerate(sites) for i, j, w in corners(site)]
        n, i, j, w = map(np.array, zip(*points))
        total = np.zeros(len(sites))
        for hour in range(start, start + 24):
            for col in (0, 1):
                mask = j // 1024 == col
                if mask.any():
                    field = self.read('t2m', hour, 0, col)
                    values = kelvin(field[0, i[mask], j[mask] % 1024])
                    np.add.at(total, n[mask], values * w[mask])
        return total / 24 - 273.15

    def history(self, site, first, end):
        """Daily means for one site, [first, end). Read each 4x4 block once."""
        lo, hi = [(d - EPOCH).days * 24 for d in (first, end)]
        self.check_range(lo, hi)
        span, height, width = self.chunk
        if span != 67584:
            raise ValueError('Use geo store for historical sampling')
        groups = {}
        for i, j, weight in corners(site):
            groups.setdefault((i // height, j // width), []).append((i % height, j % width, weight))
        values = np.zeros(hi - lo)
        for part in range(lo // span, (hi - 1) // span + 1):
            start = part * span
            left, right = max(start, lo), min(start + span, hi)
            for (row, col), points in groups.items():
                block = self.read('t2m', part, row, col)
                for i, j, weight in points:
                    values[left-lo:right-lo] += weight * kelvin(block[left-start:right-start, i, j])
        return values.reshape(-1, 24).mean(axis=1) - 273.15


def advance_calendar(store, plan, years, save, archive=None):
    """One pass per site, resumed by site. Commit a calendar only at 100%."""
    import hashlib
    import json
    from datetime import timedelta
    sites = store.manifest['sites']
    windows = sorted(plan)
    days = sorted({d for _, group in windows for d in group})
    if (len(dict(windows)) != 366 or any(len(set(group)) != 220 or len(group) != 220
                                         for _, group in windows)):
        raise ValueError('Invalid normal calendar')
    first, end = days[0], days[-1] + timedelta(days=1)
    indices = np.array([[(d - first).days for d in group] for _, group in windows])
    identity = hashlib.sha256(json.dumps([sites, years, str(first), indices.tolist()],
                                         sort_keys=True).encode()).hexdigest()
    cache = store.value
    existing = cache.get('normalCalendar', {})
    if existing.get('arcoId') == identity and set(existing['meansC']) == set(dict(windows)):
        for row in existing['meansC'].values():
            store.vector(row)
        return existing['meansC']
    progress = cache.setdefault('arcoProgress', {'id': identity, 'sites': []})
    rows = progress['sites']
    if progress['id'] != identity or len(rows) > len(sites):
        raise ValueError('Historical sample identity mismatch')
    # Check against independent archived NetCDF days, including all available years.
    overlap = [d for d in days if str(d) in cache['era5']]
    if len(overlap) < 220:
        raise ValueError('Missing reference samples')
    check = np.array([store.vector(cache['era5'][str(d)]) for d in overlap])
    offsets = [(d - first).days for d in overlap]
    archive = archive or Arco('geo')
    for index in range(len(rows), len(sites)):
        daily = archive.history(sites[index], first, end)
        if (daily.shape != ((end - first).days,) or not np.isfinite(daily).all()
                or daily.min() < -100 or daily.max() > 70
                or not np.allclose(daily[offsets], check[:, index], atol=.02, rtol=0)):
            raise ValueError('ERA5 daily overlap mismatch')
        rows.append(daily[indices].mean(axis=1).round(6).tolist())
        if len(rows) % 10 == 0 or len(rows) == 1:
            save(store.path, cache)
            print('ERA5 historical sites:', len(rows), '/', len(sites), flush=True)
    matrix = np.asarray(rows)
    if matrix.shape != (len(sites), 366):
        raise ValueError('Incomplete ERA5 calendar')
    annual = {key: store.vector(matrix[:, i]).tolist() for i, (key, _) in enumerate(windows)}
    for key, row in existing.get('meansC', {}).items():
        if not np.allclose(store.vector(row), annual[key], atol=.02, rtol=0):
            raise ValueError('ERA5 seasonal mean mismatch')
    cache['normalCalendar'] = {'years': years, 'windowDays': 5, 'arcoId': identity, 'meansC': annual}
    del cache['arcoProgress']
    save(store.path, cache)
    return annual
