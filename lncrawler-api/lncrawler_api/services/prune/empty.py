"""Phase 2: sources with no chapter content."""

from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from django.db.models import Count, Exists, OuterRef, Prefetch

from lncrawler_api.models import (
    Chapter,
    Comment,
    NovelFromSource,
    ReadingHistory,
    SourceVote,
)
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.services.prune.common import PruneCommand
from lncrawler_api.utils import chapter_access, chapter_utils


class EmptySourcesMixin:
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

    def _repair_has_content(
        self: PruneCommand, source: NovelFromSource, base: str
    ) -> bool:
        """Re-check the flagged chapters on disk; repair has_content only on --apply.

        The bodies are asked for by ``body_ref`` (``chapter_access.body_path``), not by
        position: a v3 body is ``json/<sha1(key)[:16]>.json``, which a position-named
        read cannot see — it would report every chapter of a v3 source as empty, and this
        phase would then delete the source. One streamed read; archived chapters are
        never extracted into the library. A read that fails raises, so the caller keeps the
        source instead of treating it as empty.
        """
        # ``.all()`` reads the prefetched cache when the phase loaded the
        # chapters (the phase prefetches only the content-less ones, which
        # are exactly the pending ones).
        pending = [
            chapter
            for chapter in source.chapters.all()  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
            if not chapter.has_content
        ]
        if not pending:
            return True  # every chapter already has content
        names = {chapter.pk: chapter_access.body_path(chapter) for chapter in pending}
        data = dict(
            cast(
                Iterable[tuple[str, dict[str, Any]]],
                chapter_utils.iter_source_chapters(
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

    def _keep_reason(self: PruneCommand, source: NovelFromSource) -> str | None:
        """Why a source flagged empty must be kept, or None when it may be deleted.

        ``has_content`` is a cached column written at import time, so an import
        that ran before the bodies landed leaves it False while the files are on
        disk. Deletion is destructive, so the files are re-checked first.
        """
        base = source.absolute_source_path
        if not base:
            return None
        # ``_phase_empty_sources`` annotates the row count; direct callers pay the EXISTS.
        chapter_rows = getattr(source, "_chapter_rows", None)
        has_chapter_rows = (
            chapter_rows > 0 if chapter_rows is not None else source.chapters.exists()  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        )
        if not has_chapter_rows:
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

    def _phase_empty_sources(self: PruneCommand) -> None:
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
            )
            .select_related("novel", "external_source")
            # Only the content-less chapters are prefetched:
            # ``_repair_has_content`` re-checks exactly those on disk, and
            # every chapter of these sources is content-less by construction
            # (the filter above). The ``Count`` annotation still counts
            # every chapter row; a Prefetch queryset does not affect it.
            .prefetch_related(
                Prefetch("chapters", queryset=Chapter.objects.filter(has_content=False))
            )
            .annotate(_chapter_rows=Count("chapters")),
            field="novel_id",
        )
        examined = 0
        last_pk: int | None = None
        for source in self._window(empties, "empty").iterator(chunk_size=20):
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
