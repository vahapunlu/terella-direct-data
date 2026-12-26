"""Resume existing ADS work. Never race an active request or delete remote jobs."""
from datetime import datetime, timedelta, timezone
import time

from ecmwf.datastores import Client
from credentials import read_key

DATASET = 'cams-global-atmospheric-composition-forecasts'


class Deferred(Exception):
    pass


def client():
    return Client(url='https://ads.atmosphere.copernicus.eu/api', key=read_key('ads'),
                  timeout=45, maximum_tries=1, progress=False, cleanup=False,
                  log_callback=lambda *args, **kwargs: None)


def select_job(api, request, now):
    # No public job identifiers. This account's ADS history survives runner timeouts.
    for status in ('accepted', 'running'):
        active = api.get_jobs(status=status, limit=10).request_ids
        if active:
            job = api.get_remote(active[0])
            if job.collection_id == DATASET and job.request == request:
                return job
            raise Deferred('cams-queue-pending')
    # A job can finish between the last timeout and this run.
    for key in api.get_jobs(status='successful', sortby='-created', limit=3).request_ids:
        job = api.get_remote(key)
        if job.collection_id == DATASET and job.request == request:
            return job
    for key in api.get_jobs(status='rejected', sortby='-created', limit=1).request_ids:
        job = api.get_remote(key)
        if (job.collection_id == DATASET and
                now - job.created_at.replace(tzinfo=timezone.utc) < timedelta(hours=4)):
            raise Deferred('cams-queue-backoff')
    return api.submit(DATASET, request)


def download(api, request, path, now, seconds=390):
    job = select_job(api, request, now)
    deadline = time.monotonic() + seconds
    while True:
        status = job.status
        if status == 'successful':
            job.download(str(path))
            return
        if status == 'rejected':
            try:
                job.get_results()
            except Exception as error:
                if 'maximum number queued requests' in str(error).lower():
                    raise Deferred('cams-queue-full') from None
                raise
            raise ValueError('ADS rejection')
        if status not in ('running', 'accepted'):
            raise ValueError('ADS job failed')
        if time.monotonic() >= deadline:
            raise Deferred('cams-queue-pending')
        time.sleep(15)
