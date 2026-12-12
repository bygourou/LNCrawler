"""Constants and pure helpers shared by the prune phases."""

import logging
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger("lncrawler_api")

# A novel is never pruned before it has had time to settle, so a fresh crawl
# (or a bad first import) cannot be wiped before it is even reviewed.
MIN_NOVEL_AGE = timedelta(days=7)


class PruneCommandState:
    """The attribute contract the prune command sets in ``handle()`` before running phases.

    The phase mixins only declare what they read; ``prune_library.Command``
    (and the purge commands, for the attributes they share) provides the values,
    plus ``stdout``/``style`` from ``BaseCommand``.
    """

    apply: bool
    limit: int
    sleep: float
    force: bool
    percent: float
    sweep_unregistered: bool
    source_ids: list[int] | None
    root: str
    trash_root: str
    age_cutoff: datetime
    deleted: int
    examined: int
    cursor_scope: str
    cursor: dict[str, Any]
    stdout: Any  # django.core.management.base.BaseCommand.stdout
    style: Any  # django.core.management.base.BaseCommand.style
