"""The dead-source set: hosts no enabled crawler serves any more.

A site with no enabled crawler (a removed file, or a row in
``sources/disabled.yaml`` with no crawler at all) counts as dead here.
"""

from lncrawler_api.services.prune.common import logger
from lncrawler_api.services.source_registry import load_registry


class HandledSourcesMixin:
    def _load_handled_sources(self) -> set[str]:
        """Names, keys and hosts served by an enabled crawler.

        The registry view is ``services.source_registry``'s, the one ``sync_source_registry``
        writes ``status`` from: a ``key`` override counts here as it counts there, and
        a host also served by an enabled crawler stays live. Disabled crawlers
        (``is_disabled`` / ``disable_reason``) and sites disabled as data in
        `sources/disabled.yaml` (no crawler at all) are skipped entirely, so
        their sources count as dead. An empty set means the registry could not be read:
        callers must skip, not delete.
        """
        registry = load_registry()
        if registry is None:
            logger.warning("prune_library: could not load crawler registry")
            return set()
        return {handle for handle, entry in registry.items() if entry.enabled}
