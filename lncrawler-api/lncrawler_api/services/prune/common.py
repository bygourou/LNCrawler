"""Constants and pure helpers shared by the prune phases."""

import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any, Protocol

from django.db.models import QuerySet

logger = logging.getLogger("lncrawler_api")

# A novel is never pruned before it has had time to settle, so a fresh crawl
# (or a bad first import) cannot be wiped before it is even reviewed.
MIN_NOVEL_AGE = timedelta(days=7)


class PruneCommand(Protocol):
    """The composed prune command surface the phase mixins run on.

    ``prune_library.Command`` mixes the phase mixins into one class, so a method
    in one mixin legitimately touches attributes set by ``handle()`` and methods
    contributed by the other mixins. The mixins annotate ``self`` with this
    protocol instead of inheriting from each other (which would break the
    command's MRO); the command itself satisfies it structurally.
    """

    stdout: Any
    style: Any
    root: str
    trash_root: str
    apply: bool
    limit: int
    sleep: float
    force: bool
    percent: float
    sweep_unregistered: bool
    source_ids: list[int] | None
    age_cutoff: datetime
    deleted: int
    examined: int
    cursor_scope: str
    cursor: dict[str, Any]

    def _sample(self, queryset: QuerySet[Any], field: str = ...) -> QuerySet[Any]: ...

    def _window(
        self, queryset: QuerySet[Any], phase: str, order: str = ...
    ) -> QuerySet[Any]: ...

    def _advance(self, phase: str, last_pk: object, examined: int) -> None: ...

    def _scope_sources(self, queryset: QuerySet[Any]) -> QuerySet[Any]: ...

    def _delete_source_named(
        self,
        source: Any,
        reason: str,
        prepare: Callable[[Any], None] | None = ...,
    ) -> bool: ...

    def _move_to_trash(self, rel: str | None, files: Any) -> str | None: ...

    def _audit(self, entry: dict[str, Any]) -> None: ...

    def _maybe_sleep(self) -> None: ...

    def _chapter_files_on_disk(self, base: str) -> bool: ...

    def _repair_has_content(self, source: Any, base: str) -> bool: ...

    def _source_has_user_data(self, source: Any) -> bool: ...

    def _load_cursor(self) -> dict[str, Any]: ...

    def _cursor_key(self, phase: str) -> str: ...

    def _save_cursor(self) -> None: ...

    def _keep_reason(self, source: Any) -> str | None: ...

    def _known_top_level_folders(self) -> set[str]: ...

    def _crawling_folders(self) -> set[str]: ...

    def _apply_decision(
        self, decision: dict[str, Any], pending_delete_ids: Iterable[int] = ...
    ) -> dict[str, Any]: ...

    def _phase_unregistered_folders(self) -> None: ...

    def _phase_orphan_novels(self) -> None: ...

    def _phase_empty_sources(self) -> None: ...

    def apply_decisions(self, report: dict[str, Any]) -> dict[str, Any]: ...

    def _apply_target(
        self,
        decision: dict[str, Any],
        source: Any,
        pending_delete_ids: Iterable[int] = ...,
    ) -> Any: ...
