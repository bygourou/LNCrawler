"""The job process's half of the lease.

The supervisor claims a job and takes a 300 s lease on it (``crawler_supervisor.py``).
The job is a blocking subprocess, so the job process owns that lease from then on: a
daemon thread renews it every 60 s, with its own DB connection and a ``try/except`` with
retry, so a transient Postgres blip does not silently stop the renewal. If the renewal
stops for the whole window (a freeze, a kill -9), the supervisor puts the job back in the
queue -- without spending a retry, and with ``attempt`` bumped, so this process's writes
are then fenced out (``Job.save_fenced`` and the ``attempt=`` guards of the downloader).
"""

import logging
import threading
from datetime import timedelta
from typing import cast
from uuid import UUID

from django.db import close_old_connections, connection
from django.utils import timezone
from job_lease import LEASE_SECONDS, RENEW_EVERY_SECONDS

from ..models import Job

logger = logging.getLogger("lncrawler_api")

# The statuses a lease can be renewed on: a finished job holds none. Derived from the model,
# so a status that becomes terminal there stops being renewable here too.
RUNNING_STATUSES = tuple(
    status
    for status, _label in Job.STATUS_CHOICES
    if status not in Job.TERMINAL_STATUSES
)


# The attempt this process was claimed with, read once at startup and never re-read: a
# zombie that re-read the row would fence on the live attempt's number and write as it.
_claim_attempt: int | None = None


def pin(attempt: int | None) -> None:
    """Remember the attempt this process was claimed with (None unpins)."""
    global _claim_attempt
    _claim_attempt = attempt


def unpin() -> None:
    pin(None)


def current_attempt(job_id: UUID | str) -> int | None:
    """The attempt this process was claimed with, or None when the job row is gone."""
    return Job.objects.filter(pk=job_id).values_list("attempt", flat=True).first()


def renew(job_id: UUID | str, attempt: int | None, seconds: int) -> bool:
    """Extend the lease of ``job_id`` if ``attempt`` still owns it; return whether it did.

    Only while the job still runs: a finished attempt clears its lease, and renewing it
    afterwards would hold folder moves for five more minutes for nothing.
    """
    extended = Job.objects.filter(
        pk=job_id, attempt=attempt, status__in=RUNNING_STATUSES
    ).update(lease_until=timezone.now() + timedelta(seconds=seconds))
    return bool(extended)


def _renew_loop(
    job_id: UUID | str,
    attempt: int | None,
    stop: threading.Event,
    every: float,
    seconds: int,
) -> None:
    while not stop.wait(every):
        try:
            # A background thread gets no request-cycle cleanup: CONN_MAX_AGE and a DB
            # restart both leave a dead wrapper behind.
            close_old_connections()
            if not renew(job_id, attempt, seconds):
                logger.warning(
                    "Job %s is no longer attempt %s (it was reclaimed): stopping the lease renewal",
                    job_id,
                    attempt,
                )
                break
        except Exception:
            logger.exception("Lease renewal failed; retrying at the next beat")
    try:
        connection.close()
    except Exception as exc:  # noqa: BLE001 -- cleanup on thread exit must not raise
        logger.debug("Closing the lease thread connection failed: %s", exc)


def start_renewal(
    job_id: UUID | str,
    attempt: int | None,
    every: float = RENEW_EVERY_SECONDS,
    seconds: int | None = None,
) -> threading.Event:
    """Start renewing the lease of this job in a daemon thread; returns its stop event."""
    pin(attempt)
    stop = threading.Event()
    threading.Thread(
        target=_renew_loop,
        args=(
            job_id,
            attempt,
            stop,
            every,
            LEASE_SECONDS if seconds is None else seconds,
        ),
        name="job-lease-renewal",
        daemon=True,
    ).start()
    return stop


def _fence(job: Job | None) -> Job | None:
    """Mark ``job`` with the attempt this process was claimed with.

    Both ``fence_attempt`` (used by ``save_fenced``) and ``attempt`` carry the pinned
    value, so a write that filters on ``attempt=job.attempt`` is fenced too. Without a pin
    nothing is fenced, instead of comparing the row against the value just read.
    """
    if job is not None:
        job.fence_attempt = _claim_attempt  # type: ignore[assignment]  # fence_attempt is an unannotated model class attribute (cross-group)
        if _claim_attempt is not None:
            job.attempt = _claim_attempt
    return job


def load(job_id: UUID | str) -> Job:
    """The job row, fenced on the attempt this process was claimed with."""
    return cast(Job, _fence(Job.objects.get(id=job_id)))


def load_or_none(job_id: UUID | str) -> Job | None:
    """As ``load``, for callers that handle a missing row."""
    return _fence(Job.objects.filter(id=job_id).first())
