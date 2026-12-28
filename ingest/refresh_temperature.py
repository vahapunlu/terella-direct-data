"""Publish the complete GFS day plus optional, independently checkable calibration inputs."""
from datetime import date, datetime, timezone, timedelta
import json
import math
from pathlib import Path
import subprocess
import sys

from refresh_climate_support import YEARS, atomic_json, calibration_days

ROOT = Path(__file__).resolve().parents[1]


def evidence(day, manifest, cache, normal):
    # No candidate offsets or acceptance flags: the consumer fits and checks each
    # country from chronological pairs. Do not use yesterday's seasonal window.
    key, count = manifest['siteKey'], len(manifest['sites'])
    source = normal['source']
    if (cache['schema'] != 1 or cache['siteKey'] != key or normal['siteKey'] != key
            or normal['schema'] != 1 or normal['builtFor'] != str(day)
            or normal['siteCount'] != count or normal['daysPerSite'] != 220
            or source['model'] != 'Copernicus ERA5' or source['years'] != YEARS
            or source['dailyStatistic'] != 'mean' or source['hourlyFrequency'] != 1
            or source['windowDays'] != 5 or source['timeZone'] != 'UTC'
            or source['sourceGridDegrees'] != .25 or source['interpolation'] != 'bilinear'):
        raise ValueError('Incompatible reference')

    def vector(row):
        if len(row) != count or not all(type(x) in (float, int) and math.isfinite(x)
                                        and -100 <= x <= 70 for x in row):
            raise ValueError('Incomplete reference vector')
        return row

    fit, check = calibration_days(day)
    rows = []
    for stamp in map(str, fit + check):
        era, gfs = vector(cache['era5'][stamp]), vector(cache['gfs'][stamp])
        rows.append({'day': stamp, 'era5MinusGfsC': [round(a-b, 6) for a, b in zip(era, gfs)]})
    return {'schema': 1, 'siteKey': key, 'normalFor': str(day), 'normalC': vector(normal['meansC']),
            'source': source, 'daysPerSite': normal['daysPerSite'], 'pairs': rows}


def attach_reference(candidate, root):
    def read(name):
        return json.loads((root / 'data' / name).read_text())

    result = dict(candidate)
    result.pop('regionalEvidence', None)
    try:
        today = candidate['todayCache']
        manifest = read('sample-sites.json')
        if today['siteKey'] != manifest['siteKey']:
            raise ValueError('Mismatched samples')
        result['regionalEvidence'] = evidence(date.fromisoformat(today['date']), manifest,
                                              read('climate-support-cache.json'),
                                              read('era5-normal-candidate.json'))
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print('Regional evidence unavailable; retaining raw GFS:', type(exc).__name__)
    return result


def main():
    now = datetime.now(timezone.utc)
    target = now.date() if now.hour >= 5 else (now - timedelta(days=1)).date()
    out = ROOT / 'data/temperature-candidate.json'
    previous = json.loads(out.read_text()) if out.exists() else None
    candidate = previous
    if not previous or previous['todayCache']['date'] < str(target):
        part = out.with_suffix('.download')
        subprocess.run([sys.executable, str(ROOT/'ingest/build_temperature_candidate.py'),
                        '--date', str(target), '--cycle', '00', '--target-day', str(target),
                        '--output', str(part)], check=True, timeout=600)
        candidate = json.loads(part.read_text())
        part.unlink()
    # An overnight normal may be one day newer than the last published forecast.
    if candidate['todayCache']['date'] == str(now.date()):
        candidate = attach_reference(candidate, ROOT)
    if candidate != previous:
        atomic_json(out, candidate)
    else:
        print('Daily temperature unchanged')


if __name__ == '__main__':
    main()
