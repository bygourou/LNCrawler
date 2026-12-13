"""Registry resolution, ``status`` sync and the one-time ``key`` fill.

The registry itself is faked here: 466 real crawlers (plus 238 `disabled.yaml` rows) take seconds to load and none of them is what these rules are about. ``PruneHandledSourcesTests`` in ``test_source_maintenance`` keeps
checking the same view against real-shaped classes.
"""

import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase

from lncrawler_api.models import ExternalSource
from lncrawler_api.services import source_registry
from lncrawler_api.services.source_registry import (
    RegistryEntry,
    backfill_keys,
    entry_for,
    load_registry,
    sync_disabled_statuses,
)


def _ensure_crawler_path() -> None:
    crawler_path = str(Path(settings.BASE_DIR).parent / "lncrawler-crawler")
    if crawler_path not in sys.path:
        sys.path.insert(0, crawler_path)


def _fake_crawler(
    name: str,
    hosts: list[str],
    is_disabled: bool = False,
    disable_reason: str | None = None,
    key: str | None = None,
) -> Any:
    """A class shaped like ``Crawler`` after ``sources._register``: it carries its key."""
    cls: Any = type(
        name,
        (),
        {
            "source_name": name,
            "base_url": [f"https://{host}/" for host in hosts],
            "is_disabled": is_disabled,
            "disable_reason": disable_reason,
        },
    )
    cls.key = key or hosts[0]
    return cls


class _StaleRows:
    """A ``values_list`` result frozen before the write that consumes it."""

    def __init__(self, rows: Any) -> None:
        self._rows = rows

    def iterator(self) -> Iterator[Any]:
        return iter(self._rows)


def _registry(classes: list[Any], disabled_rows: Iterable[Any] = ()) -> Any:
    _ensure_crawler_path()
    with (
        patch("lncrawl.core.sources.crawler_list", classes),
        patch("lncrawl.core.sources.load_sources"),
        patch("lncrawl.core.sources.load_disabled", return_value=list(disabled_rows)),
    ):
        return load_registry()


def _disabled_row(
    domain: str,
    reason: str = "blocked",
    text: str = "blocked in a real browser",
    hosts: Iterable[str] = (),
) -> Any:
    """A `disabled.yaml` row shaped like `DisabledEntry`."""
    _ensure_crawler_path()
    from lncrawl.core.sources import DisabledEntry

    return DisabledEntry(domain, reason, text, tuple(hosts))


class LoadRegistryTests(TestCase):
    def test_every_handle_of_a_crawler_names_it(self) -> None:
        registry = _registry(
            [_fake_crawler("site.example", ["site.example", "mirror.example"])]
        )

        self.assertEqual(registry["site.example"], RegistryEntry("site.example", True))
        self.assertEqual(
            registry["mirror.example"], RegistryEntry("site.example", True)
        )

    def test_a_key_override_is_a_handle_of_its_own(self) -> None:
        # With a `key` override, the site's identity is neither its name nor a host.
        crawler = _fake_crawler(
            "moved.example", ["moved.example"], key="original.example"
        )
        registry = _registry([crawler])

        self.assertEqual(
            registry["original.example"], RegistryEntry("original.example", True)
        )
        self.assertEqual(
            registry["moved.example"], RegistryEntry("original.example", True)
        )

    def test_disabled_crawlers_are_marked(self) -> None:
        for flag in ({"is_disabled": True}, {"disable_reason": "cloudflare"}):
            registry = _registry(
                [_fake_crawler("gone.example", ["gone.example"], **cast(Any, flag))]
            )
            self.assertFalse(registry["gone.example"].enabled, flag)

    def test_a_host_shared_with_an_enabled_crawler_stays_enabled(self) -> None:
        # Either order: prune's rule, which this view replaces, resolved it the same way.
        disabled = _fake_crawler("old.example", ["shared.example"], is_disabled=True)
        enabled = _fake_crawler("new.example", ["shared.example"])
        for order in ([disabled, enabled], [enabled, disabled]):
            registry = _registry(order)
            self.assertTrue(registry["shared.example"].enabled, order)

    def test_a_yaml_row_resolves_as_disabled_with_its_kind_and_text(self) -> None:
        # No crawler class exists for the host; the row is the registry entry,
        # carrying the identity its deleted stub derived and every host it answered to.
        row = _disabled_row("gone.example", hosts=["m.gone.example"])
        registry = _registry([], [row])

        expected = RegistryEntry(
            "gone.example", False, "blocked", "blocked in a real browser"
        )
        self.assertEqual(registry["gone.example"], expected)
        self.assertEqual(registry["m.gone.example"], expected)

    def test_an_enabled_crawler_sharing_a_yaml_host_stays_enabled(self) -> None:
        # The loader refuses this collision in the real registry; the view still applies
        # prune's rule if a fake (or a subdomain crawler) presents it.
        registry = _registry(
            [_fake_crawler("new.example", ["shared.example"])],
            [_disabled_row("shared.example")],
        )

        self.assertTrue(registry["shared.example"].enabled)

    def test_a_registry_that_cannot_load_gives_nothing(self) -> None:
        _ensure_crawler_path()
        with (
            patch(
                "lncrawl.core.sources.load_sources", side_effect=RuntimeError("boom")
            ),
            self.assertLogs("lncrawler_api", level="WARNING"),
        ):
            self.assertIsNone(load_registry())

    def test_the_key_wins_over_the_name(self) -> None:
        registry = _registry(
            [
                _fake_crawler("old.example", ["old.example"], is_disabled=True),
                _fake_crawler("new.example", ["new.example"], key="moved.example"),
            ]
        )
        # A row whose stale name still names the disabled crawler, but whose key is the live one.
        entry = entry_for(registry, "old.example", "moved.example")

        self.assertEqual(entry, RegistryEntry("moved.example", True))


class SyncDisabledStatusesTests(TestCase):
    def _ext(
        self, source_name: str, status: str = "alive", key: str | None = None
    ) -> ExternalSource:
        return ExternalSource.objects.create(
            source_name=source_name, status=status, key=key
        )

    def test_sets_and_clears_disabled(self) -> None:
        registry = _registry(
            [
                _fake_crawler("gone.example", ["gone.example"], is_disabled=True),
                _fake_crawler("back.example", ["back.example"]),
            ]
        )
        gone = self._ext("gone.example")
        back = self._ext("back.example", status="disabled")

        self.assertEqual(sync_disabled_statuses(registry), (1, 1))
        gone.refresh_from_db()
        back.refresh_from_db()
        self.assertEqual(gone.status, "disabled")
        self.assertEqual(back.status, "alive")

    def test_a_dead_row_is_left_alone_either_way(self) -> None:
        # `dead` is a person's decision and neither crawler state makes the site updatable.
        registry = _registry(
            [
                _fake_crawler("gone.example", ["gone.example"], is_disabled=True),
                _fake_crawler("back.example", ["back.example"]),
            ]
        )
        on_gone = self._ext("gone.example", status="dead")
        on_back = self._ext("back.example", status="dead")

        self.assertEqual(sync_disabled_statuses(registry), (0, 0))
        on_gone.refresh_from_db()
        on_back.refresh_from_db()
        self.assertEqual(on_gone.status, "dead")
        self.assertEqual(on_back.status, "dead")

    def test_a_row_marked_dead_after_the_read_is_not_written(self) -> None:
        # The plan is a snapshot: `to_disable` was computed while the row was alive, and a
        # person marks it dead before the update can land. `dead` wins, and the write
        # reports nothing, since it wrote nothing.
        registry = _registry(
            [_fake_crawler("gone.example", ["gone.example"], is_disabled=True)]
        )
        row = self._ext("gone.example")
        read = ExternalSource.objects.values_list

        def stale_plan(*args: Any, **kwargs: Any) -> _StaleRows:
            plan = list(read(*args, **kwargs))
            ExternalSource.objects.filter(pk=row.pk).update(status="dead")
            return _StaleRows(plan)

        with (
            patch.object(ExternalSource.objects, "values_list", stale_plan),
            self.assertLogs("lncrawler_api", level="INFO") as logs,
        ):
            self.assertEqual(sync_disabled_statuses(registry), (0, 0))

        row.refresh_from_db()
        self.assertEqual(row.status, "dead")
        self.assertTrue(
            any(
                "planned 1 -> disabled" in line and "wrote 0 and 0" in line
                for line in logs.output
            ),
            logs.output,
        )

    def test_a_row_no_crawler_serves_keeps_its_status(self) -> None:
        # A removed crawler is prune's *dead*, not the registry's business; an already
        # disabled row stays disabled, since nothing can update it either.
        registry = _registry([])
        removed = self._ext("removed.example", status="disabled")

        self.assertEqual(sync_disabled_statuses(registry), (0, 0))
        removed.refresh_from_db()
        self.assertEqual(removed.status, "disabled")

    def test_a_keyed_row_is_resolved_by_its_key(self) -> None:
        # The name names no crawler at all: only the key can say this row is disabled now.
        registry = _registry(
            [
                _fake_crawler(
                    "new.example",
                    ["new.example"],
                    key="moved.example",
                    is_disabled=True,
                ),
            ]
        )
        row = self._ext("old.example", key="moved.example")

        self.assertEqual(sync_disabled_statuses(registry), (1, 0))
        row.refresh_from_db()
        self.assertEqual(row.status, "disabled")

    def test_a_keyed_row_whose_key_no_crawler_serves_keeps_its_status(self) -> None:
        # The key is the identity: a key nothing answers to leaves the row unresolved
        # even when its old name still names a live crawler. Re-resolving it by name is how the
        # old fallback resurrected a row whose site had moved away.
        registry = _registry([_fake_crawler("site.example", ["site.example"])])
        row = self._ext("site.example", status="disabled", key="moved.example")

        self.assertIsNone(entry_for(registry, "site.example", "moved.example"))
        self.assertEqual(sync_disabled_statuses(registry), (0, 0))
        row.refresh_from_db()
        self.assertEqual(row.status, "disabled")

    def test_a_yaml_row_sets_disabled_and_reenabling_clears_it(self) -> None:
        # The row sets `disabled`; removing the row and restoring
        # an enabled crawler (the only way a site becomes crawlable again) clears it.
        row = self._ext("gone.example")
        disabled_registry = _registry(
            [], [_disabled_row("gone.example", "paywall", "coins only")]
        )

        self.assertEqual(sync_disabled_statuses(disabled_registry), (1, 0))
        row.refresh_from_db()
        self.assertEqual(row.status, "disabled")

        enabled_registry = _registry([_fake_crawler("gone.example", ["gone.example"])])
        self.assertEqual(sync_disabled_statuses(enabled_registry), (0, 1))
        row.refresh_from_db()
        self.assertEqual(row.status, "alive")

    def test_a_yaml_row_alone_removed_leaves_the_row_disabled(self) -> None:
        # Deleting the row without restoring a crawler makes the
        # site unresolved, not enabled — nothing can update it, so it stays disabled.
        row = self._ext("gone.example", status="disabled")

        self.assertEqual(sync_disabled_statuses(_registry([])), (0, 0))
        row.refresh_from_db()
        self.assertEqual(row.status, "disabled")

    def test_a_keyed_row_is_resolved_by_a_yaml_identity(self) -> None:
        # A row keyed while the stub existed keeps resolving by that key, now the YAML
        # row's domain — the stub's derived key, carried over unchanged.
        registry = _registry([], [_disabled_row("gone.example")])
        row = self._ext("old-name.example", key="gone.example")

        self.assertEqual(sync_disabled_statuses(registry), (1, 0))
        row.refresh_from_db()
        self.assertEqual(row.status, "disabled")

    def test_it_is_idempotent(self) -> None:
        registry = _registry(
            [
                _fake_crawler(
                    "gone.example", ["gone.example"], disable_reason="closed"
                ),
                _fake_crawler("back.example", ["back.example"]),
            ]
        )
        self._ext("gone.example")
        self._ext("back.example", status="disabled")

        sync_disabled_statuses(registry)
        self.assertEqual(sync_disabled_statuses(registry), (0, 0))

    def test_a_registry_that_cannot_load_writes_nothing(self) -> None:
        row = self._ext("site.example", status="disabled")
        with patch.object(source_registry, "load_registry", return_value=None):
            self.assertEqual(sync_disabled_statuses(), (0, 0))
        row.refresh_from_db()
        self.assertEqual(row.status, "disabled")


class BackfillKeysTests(TestCase):
    def _ext(self, source_name: str, key: str | None = None) -> ExternalSource:
        return ExternalSource.objects.create(source_name=source_name, key=key)

    def test_fills_only_null_keys(self) -> None:
        registry = _registry(
            [
                _fake_crawler("one.example", ["one.example"]),
                _fake_crawler("two.example", ["two.example"]),
            ]
        )
        filled = self._ext("one.example")
        kept = self._ext("two.example", key="an-older-key")

        self.assertEqual(backfill_keys(registry), (1, []))
        filled.refresh_from_db()
        kept.refresh_from_db()
        self.assertEqual(filled.key, "one.example")
        # Never recomputed, even where the registry would now say something else.
        self.assertEqual(kept.key, "an-older-key")

    def test_a_row_no_crawler_serves_stays_null(self) -> None:
        registry = _registry([])
        row = self._ext("removed.example")

        self.assertEqual(backfill_keys(registry), (0, []))
        row.refresh_from_db()
        self.assertIsNone(row.key)

    def test_two_rows_of_one_crawler_take_one_key(self) -> None:
        # One crawler, several crawled hosts -> several rows, but `key` is unique. The row
        # named like the key gets it; the other is reported and stays resolvable by name.
        registry = _registry(
            [_fake_crawler("main.example", ["main.example", "other.example"])]
        )
        other = self._ext("other.example")
        main = self._ext("main.example")

        filled, conflicts = backfill_keys(registry)
        self.assertEqual(filled, 1)
        self.assertEqual(len(conflicts), 1)
        main.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(main.key, "main.example")
        self.assertIsNone(other.key)
        self.assertIn("other.example", conflicts[0])

    def test_neither_row_named_like_the_key_the_oldest_takes_it(self) -> None:
        # Three rows for one crawler, none named exactly like the key: the tie-break is age,
        # not `source_name` order. They are created in reverse alphabetical order, so a
        # candidate list left in the model's `ordering = ['source_name']` would hand the key to
        # `aaa.example`, the newest of the three.
        registry = _registry(
            [
                _fake_crawler(
                    "main.example",
                    ["main.example", "zzz.example", "mmm.example", "aaa.example"],
                )
            ]
        )
        oldest = self._ext("zzz.example")
        middle = self._ext("mmm.example")
        newest = self._ext("aaa.example")

        filled, conflicts = backfill_keys(registry)
        self.assertEqual(filled, 1)
        self.assertEqual(len(conflicts), 2)
        oldest.refresh_from_db()
        middle.refresh_from_db()
        newest.refresh_from_db()
        self.assertEqual(oldest.key, "main.example")
        self.assertIsNone(middle.key)
        self.assertIsNone(newest.key)
        self.assertEqual(
            sorted(conflicts),
            [
                "aaa.example -> main.example",
                "mmm.example -> main.example",
            ],
        )

    def test_a_rerun_reports_the_same_conflict_and_writes_nothing(self) -> None:
        registry = _registry(
            [_fake_crawler("main.example", ["main.example", "other.example"])]
        )
        self._ext("other.example")
        self._ext("main.example")

        backfill_keys(registry)
        self.assertEqual(
            backfill_keys(registry), (0, ["other.example -> main.example"])
        )

    def test_a_key_already_taken_is_never_overwritten(self) -> None:
        registry = _registry([_fake_crawler("main.example", ["main.example"])])
        self._ext("first.example", key="main.example")
        newcomer = self._ext("main.example")

        filled, conflicts = backfill_keys(registry)
        self.assertEqual(filled, 0)
        self.assertEqual(len(conflicts), 1)
        newcomer.refresh_from_db()
        self.assertIsNone(newcomer.key)
