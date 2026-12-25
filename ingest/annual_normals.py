"""Checkpoint an exact 366-day ERA5 calendar, without inventing missing days."""
from datetime import date, timedelta
from contextlib import contextmanager
import signal
import numpy as np


class BudgetExpired(BaseException):
    """Escape vendor retry loops before the runner loses its filesystem."""


@contextmanager
def budget(seconds):
    def stop(*_):
        raise BudgetExpired()
    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def calendar(target, years, normal_days):
    # Rotate a leap year so the most urgent window is always sampled first.
    start = date(2024, target.month, target.day)
    for offset in range(366):
        day = date(2024, 1, 1) + timedelta(days=(start.timetuple().tm_yday - 1 + offset) % 366)
        yield day.strftime('%m-%d'), [d for year in years for d in normal_days(day, year)]


def missing_batches(plan, cached):
    # Get at most one month per request. Complete today's 11-day windows first,
    # then move forward in calendar order. Never ask for a cached day again.
    groups = {}
    for _, days in plan:
        for day in days:
            if str(day) not in cached:
                groups.setdefault((day.year, day.month), set()).add(day)
    return [sorted(group) for group in groups.values()]


def compile_calendar(plan, samples):
    rows = samples.value['era5']
    vectors = {}
    means = {}
    for key, days in plan:
        if len(days) != 220 or len(set(days)) != 220:
            raise ValueError('Invalid 20-year window')
        if all(str(day) in rows for day in days):
            for day in days:
                if day not in vectors:
                    vectors[day] = samples.vector(rows[str(day)])
            means[key] = np.mean([vectors[d] for d in days], axis=0).round(6).tolist()
    return means
