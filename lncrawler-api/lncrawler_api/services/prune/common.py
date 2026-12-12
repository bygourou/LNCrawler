"""Constants and pure helpers shared by the prune phases."""

import logging
from datetime import timedelta

logger = logging.getLogger("lncrawler_api")

# A novel is never pruned before it has had time to settle, so a fresh crawl
# (or a bad first import) cannot be wiped before it is even reviewed.
MIN_NOVEL_AGE = timedelta(days=7)
