"""Phase 2: sources with no chapter content."""

from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from django.db.models import Exists, OuterRef

from lncrawler_api.models import (
    Chapter,
    Comment,
    NovelFromSource,
    ReadingHistory,
    SourceVote,
)
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.utils import chapter_access, chapter_utils

from .cursor import CursorMixin
from .deletion import DeletionMixin


class EmptySourcesMixin(CursorMixin, DeletionMixin):
    @staticmethod
    def _source_has_user_data(source: NovelFromSource) -> bool:
        if Comment.objects.filter(chapter__novel_from_source=source).exists():
            return True
        if ReadingHistory.objects.filter(source=source).exists():
            return True
        return bool(SourceVote.objects.filter(source=source).exists())

    def _chapter_files_on_disk(self, base: str) -> bool:
        """Whether the source folder holds chapter files (loose json or archive)."""
        root = Path(base)
        if (root / "json.7z").is_file():
            return True
        json_dir = root / "json"
        return json_dir.is_dir() and any(json_dir.glob("*.json"))

    def _repair_has_content(self, source: NovelFromSource, base: str) -> bool:
        """Re-check the flagged chapters on disk; repair has_content only on --apply.

        The bodies are asked for by ``body_ref`` (``chapter_access.body_path``), not by
        position: a v3 body is ``json/<sha1(key)[:16]>.json``, which a position-named
        read cannot see — it would report every chapter of a v3 source as empty, and this
        phase would then delete the source. One streamed read; archived chapters are
        never extracted into the library. A read that fails raises, so the caller keeps the
        source instead of treating it as empty.
        """
        pending = list(source.chapters.filter(has_content=False))  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        if not pending:
            return True  # every chapter already has content
        names = {chapter.pk: chapter_access.body_path(chapter) for chapter in pending}
        data = dict(
            cast(
                Iterable[tuple[str, dict[str, Any]]],
                chapter_utils.iter_source_chapters(  # type: ignore[no-untyped-call]  # iter_source_chapters is untyped in utils.chapter_utils (cross-group)
                    base, wanted_names=set(names.values()), strict=True
                ),
            )
        )
        repaired = [
            pk
            for pk, name in names.items()
            if name in data and chapter_utils.chapter_dict_has_content(data[name])
        ]
        if repaired and self.apply:
            Chapter.objects.filter(pk__in=repaired).update(has_content=True)
            refresh_chapter_stats([source.pk])
        return bool(repaired)

    def _keep_reason(self, source: NovelFromSource) -> str | None:
        """Why a source flagged empty must be kept, or None when it may be deleted.

        ``has_content`` is a cached column written at import time, so an import
        that ran before the bodies landed leaves it False while the files are on
        disk. Deletion is destructive, so the files are re-checked first.
        """
        base = source.absolute_source_path
        if not base:
            return None
        if not source.chapters.exists():  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
            if self._chapter_files_on_disk(base):
                return "chapter files on disk but no rows"
            return None
        try:
            found = self._repair_has_content(source, base)
        except Exception as exc:  # noqa: BLE001 -- any read failure keeps the source (deletion is destructive)
            # Deletion is destructive: whatever the read raised (an unreadable archive, a busy
            # source, a failed 7z), the source is kept and examined again on the next run.
            return f"unreadable ({exc})"
        return "content present on disk" if found else None

    def _phase_empty_sources(self) -> None:
        self.stdout.write("Phase 2: empty sources")
        empties = self._sample(
            self._scope_sources(
                NovelFromSource.objects.filter(
                    ~Exists(
                        Chapter.objects.filter(
                            novel_from_source_id=OuterRef("pk"), has_content=True
                        )
                    )
                )
            ).select_related("novel", "external_source"),
            field="novel_id",
        )
        examined = 0
        last_pk: int | None = None
        for source in self._window(empties, "empty").iterator():
            last_pk = source.pk
            examined += 1
            keep = self._keep_reason(source)
            if keep:
                self.stdout.write(f"  KEEP source {source.id} {source.title!r}: {keep}")
                continue
            if not self.force and self._source_has_user_data(source):
                self.stdout.write(
                    f"  SKIP source {source.id} {source.title!r}: has user data"
                )
                continue
            self._delete_source_named(source, "empty source")
        self._advance("empty", last_pk, examined)
