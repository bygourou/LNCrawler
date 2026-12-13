"""Phase cursor and the bounded candidate window."""

import os
from typing import Any, cast

from django.db.models import CharField, QuerySet
from django.db.models.functions import MD5, Cast, Substr

from lncrawler_api.utils.atomic_json import load_json, write_json_atomic

from .common import PruneCommand


class CursorMixin:
    # None for a normal run; the NovelFromSource pks of a --source-ids run.
    source_ids: list[int] | None = None

    def _load_cursor(self: PruneCommand) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            load_json(os.path.join(self.trash_root, "prune_cursor.json"), {}),  # type: ignore[no-untyped-call]  # load_json is untyped in utils.atomic_json (cross-group)
        )

    def _save_cursor(self: PruneCommand) -> None:
        if not self.apply:
            return
        os.makedirs(self.trash_root, exist_ok=True)
        write_json_atomic(
            os.path.join(self.trash_root, "prune_cursor.json"), self.cursor
        )

    def _cursor_key(self: PruneCommand, phase: str) -> str:
        return f"{phase}:{self.cursor_scope}"

    def _window(
        self: PruneCommand, queryset: QuerySet[Any], phase: str, order: str = "pk"
    ) -> QuerySet[Any, Any]:
        """Return the next batch of candidates, continuing from the saved cursor.

        Candidates are walked in ``order``; if ``--limit`` is set only that many
        are fetched, starting after the last pk seen for this phase. The cursor
        is updated by ``_advance`` once the batch is processed.
        """
        queryset = queryset.order_by(order)
        if not self.limit:
            return queryset
        start = self.cursor.get(self._cursor_key(phase))
        if start is not None:
            queryset = queryset.filter(**{f"{order}__gt": start})
        return queryset[: self.limit]

    def _advance(
        self: PruneCommand, phase: str, last_pk: object, examined: int
    ) -> None:
        """Record how far this phase got, wrapping to the start after a pass."""
        self.examined += examined
        if not self.limit:
            return
        key = self._cursor_key(phase)
        if examined < self.limit:
            self.cursor.pop(key, None)
        elif last_pk is not None:
            self.cursor[key] = last_pk if isinstance(last_pk, int) else str(last_pk)
        self._save_cursor()

    def _sample(
        self: PruneCommand, queryset: QuerySet[Any], field: str = "id"
    ) -> QuerySet[Any, Any]:
        """Keep an MD5-bucket slice of the rows, so --percent N examines ~N%.

        Keys are UUIDs, so hash the key to a uniform hex bucket instead of
        sorting randomly: the subset is stable across runs. The bucket is a
        computed predicate, so it cannot use an index.
        """
        if self.percent >= 100:
            return queryset
        bucket = Substr(MD5(Cast(field, CharField())), 1, 2)
        threshold = format(int(self.percent / 100 * 256), "02x")
        annotated = queryset.annotate(_bucket=bucket).filter(_bucket__lt=threshold)
        return cast(QuerySet[Any, Any], annotated)  # ty: ignore[redundant-cast]  # mypy needs this cast (no-any-return); ty already sees a QuerySet

    def _scope_sources(
        self: PruneCommand, queryset: QuerySet[Any]
    ) -> QuerySet[Any, Any]:
        """Narrow phase 2 sources to ``--source-ids``, else to novels past the age cutoff."""
        if self.source_ids is not None:
            return queryset.filter(pk__in=self.source_ids)
        return queryset.filter(novel__created_at__lt=self.age_cutoff)
