"""The crawler registry, seen from the API.

Two writes derive from the registry and nowhere else:

- ``sync_disabled_statuses``: ``ExternalSource.status = 'disabled'`` while the site's crawler
  is disabled — in code or as a `sources/disabled.yaml` row — back to ``alive``
  when it is re-enabled. Run at every deploy.
- ``backfill_keys``: the one-time fill of ``ExternalSource.key`` in the window.
  Never recomputed afterwards: a ``base_url`` edit would silently rewrite a key that is an
  identity.

Both need the same answer to "which crawler serves this row", so the resolution lives here,
once: one pass over the registry indexed by every handle a row can name — the crawler's
``key``, its ``source_name`` and each ``base_url`` host. ``services.prune.dead`` reads the
same view for its "handled sources" set.

The registry is imported lazily, exactly as ``utils.crawler_registry`` and
``services.prune.dead`` do, and a registry that fails to load is **fail-open**: nothing is
written, so a broken registry can never mark every source of the site disabled.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from lncrawler_api.models import ExternalSource
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.utils.lncrawler_paths import normalize_source_name

logger = logging.getLogger("lncrawler_api")


@dataclass(frozen=True)
class RegistryEntry:
    """One site as the registry describes it: its identity and whether it still fetches.

    A site disabled as data (`sources/disabled.yaml`) has no crawler class: its
    entry is built from the YAML row, `key` is the row's `domain` (the identity its deleted
    stub derived) and `disable_kind`/`disable_reason` are the row's `reason`/free text,
    the same fields a disabled crawler class carries. ``None`` while the site is enabled.
    """

    key: str
    enabled: bool
    disable_kind: str | None = None
    disable_reason: str | None = None


def crawler_enabled(cls: type[Any]) -> bool:
    """The liveness test, the same one ``crawler_registry.has_crawler`` uses.
    (A `disabled.yaml` row is not a crawler and never reaches this test.)"""
    return not (
        getattr(cls, "is_disabled", False) or getattr(cls, "disable_reason", None)
    )


def _handles(cls: type[Any]) -> Iterator[str]:
    """Every normalized name this crawler answers to.

    A crawler with several domains is one ``key`` but several hosts, and today's
    ``source_name`` is the host the novel page was crawled from, so a row may name any
    of them.
    """
    names: list[Any] = [getattr(cls, "key", ""), getattr(cls, "source_name", "")]
    base_urls = getattr(cls, "base_url", []) or []
    if isinstance(base_urls, str):
        base_urls = [base_urls]
    for url in base_urls:
        names.append(urlsplit(str(url)).hostname or "")
    for name in names:
        normalized = normalize_source_name(name)
        if normalized:
            yield normalized


def load_registry() -> dict[str, RegistryEntry] | None:
    """Every handle -> its crawler, or None when the registry cannot be read.

    ``crawler_list`` keeps the last class registered for a handle, and a host a disabled
    crawler still lists stays live when an enabled crawler serves it too (the rule of
    ``prune.dead._load_handled_sources``): a disabled entry never replaces an enabled one.
    """
    try:
        ensure_crawler_on_path()
        from lncrawl.core.sources import crawler_list, load_sources

        load_sources()
    except Exception as exc:  # noqa: BLE001 -- fail-open: a broken registry must not disable sources
        logger.warning("source registry failed to load: %s", exc)
        return None

    registry: dict[str, RegistryEntry] = {}
    for cls in crawler_list:
        enabled = crawler_enabled(cls)
        entry = RegistryEntry(
            key=normalize_source_name(getattr(cls, "key", "") or ""),
            enabled=enabled,
            disable_kind=getattr(cls, "disable_kind", None) if not enabled else None,
            disable_reason=getattr(cls, "disable_reason", None)
            if not enabled
            else None,
        )
        for handle in _handles(cls):
            previous = registry.get(handle)
            if previous is not None and previous.enabled and not entry.enabled:
                continue
            registry[handle] = entry

    # Sites disabled as data: no crawler class exists for them, so without this
    # pass they would resolve to nothing and `sync_disabled_statuses` could neither set
    # their rows disabled nor clear them when re-enabled. The loader validates the file
    # and its collision with live crawlers (`load_sources` above already ran that check);
    # an unreadable file is logged and skipped — rows it governed stay unresolved, which
    # `sync_disabled_statuses` leaves alone, never clears.
    try:
        from lncrawl.core.sources import load_disabled

        disabled_rows = load_disabled()
    except Exception as exc:  # noqa: BLE001 -- unreadable disabled.yaml leaves rows unresolved, never clears
        logger.warning(
            "sources/disabled.yaml failed to load, its sites stay unresolved: %s", exc
        )
        disabled_rows = []
    for row in disabled_rows:
        entry = RegistryEntry(
            key=normalize_source_name(row.domain),
            enabled=False,
            disable_kind=row.reason,
            disable_reason=row.disable_reason,
        )
        for handle in (row.domain,) + tuple(row.hosts):
            normalized = normalize_source_name(handle)
            if not normalized:
                continue
            previous = registry.get(normalized)
            if previous is not None and previous.enabled:
                # An enabled crawler serving the host wins, as it does over a disabled
                # crawler above; the loader's collision check makes this unreachable
                # for the real registry, and the rule keeps fakes honest.
                continue
            registry[normalized] = entry
    return registry


def entry_for(
    registry: dict[str, RegistryEntry], source_name: str | None, key: str | None = None
) -> RegistryEntry | None:
    """The crawler serving one row: its ``key`` once it has one, its name while it has none.

    Once filled, the key **is** the identity and is never recomputed, so a keyed row
    whose key no crawler answers to any more is left unresolved: it keeps its status,
    exactly as a row no crawler serves does. Only a keyless row is resolved by its name, which
    is how a v2 source is resolved.
    """
    if key:
        return registry.get(normalize_source_name(key))
    if source_name:
        return registry.get(normalize_source_name(source_name))
    return None


def sync_disabled_statuses(
    registry: dict[str, RegistryEntry] | None = None,
) -> tuple[int, int]:
    """Set and clear ``disabled`` from the registry; returns ``(set, cleared)``.

    A row whose site no crawler serves any more is left alone: prune calls that one *dead*,
    and the registry only knows about sites that still have code (or a `disabled.yaml`
    row). A ``dead`` row is left alone
    the same way, in both directions — it carries a person's decision, and neither crawler
    state makes an update possible. Idempotent: a second run writes nothing.

    The plan is taken from a snapshot, so each write re-checks the status it read and the
    counts returned are the rows actually written: a row someone marked ``dead`` in between
    stays ``dead``, and the difference is logged.
    """
    if registry is None:
        registry = load_registry()
    if registry is None:
        return 0, 0

    to_disable: list[int] = []
    to_clear: list[int] = []
    rows = ExternalSource.objects.values_list("pk", "source_name", "key", "status")
    for pk, source_name, key, status in rows.iterator():
        entry = entry_for(registry, source_name, key)
        if entry is None:
            continue
        if not entry.enabled and status not in ("disabled", "dead"):
            to_disable.append(pk)
        elif entry.enabled and status == "disabled":
            to_clear.append(pk)

    disabled = cleared = 0
    if to_disable:
        disabled = ExternalSource.objects.filter(
            pk__in=to_disable, status="alive"
        ).update(status="disabled")
    if to_clear:
        cleared = ExternalSource.objects.filter(
            pk__in=to_clear, status="disabled"
        ).update(status="alive")
    if (len(to_disable), len(to_clear)) != (disabled, cleared):
        logger.info(
            "source status changed under sync_source_registry: planned %d -> disabled, "
            "%d -> alive; wrote %d and %d",
            len(to_disable),
            len(to_clear),
            disabled,
            cleared,
        )
    return disabled, cleared


def backfill_keys(
    registry: dict[str, RegistryEntry] | None = None,
) -> tuple[int, list[str]]:
    """Fill ``ExternalSource.key`` where it is NULL; returns ``(filled, conflicts)``.

    Filled once and never recomputed: a row that already has a key is not looked at,
    even when the registry now says something else — that disagreement is the conflict the
    spec says to log, not to resolve.

    One crawler can own several rows (one per host it has been crawled from) while
    ``key`` is unique, so at most one row per key takes it: the row whose own name is that key
    (the crawler's primary host) wins, then the oldest (lowest pk — the candidate rows are read
    in pk order for exactly that tie-break). The others keep a NULL key — they are still
    resolved by name, as a v2 source is — and are reported as conflicts. The table holds one
    row per site, so a statement per filled row is the set-based write here.
    """
    if registry is None:
        registry = load_registry()
    if registry is None:
        return 0, []

    resolved: list[tuple[int, str, str]] = []
    rows = (
        ExternalSource.objects.filter(key__isnull=True)
        # `Meta.ordering` is by source_name; the stable sort below must not see that order.
        .order_by("pk")
        .values_list("pk", "source_name")
    )
    for pk, source_name in rows.iterator():
        entry = registry.get(normalize_source_name(source_name))
        if entry is None or not entry.key:
            continue
        resolved.append((pk, source_name, entry.key))
    # Stable sort: the row named exactly like its key first, the rest in the pk order read
    # above, so "named first, then oldest" holds.
    resolved.sort(key=lambda row: normalize_source_name(row[1]) != row[2])

    taken: set[str] = {
        existing_key
        for existing_key in ExternalSource.objects.exclude(key__isnull=True)
        .values_list("key", flat=True)
        .iterator()
        if existing_key is not None
    }
    filled = 0
    conflicts: list[str] = []
    for pk, source_name, key in resolved:
        if key in taken:
            conflicts.append(f"{source_name} -> {key}")
            continue
        taken.add(key)
        ExternalSource.objects.filter(pk=pk, key__isnull=True).update(key=key)
        filled += 1
    return filled, conflicts
