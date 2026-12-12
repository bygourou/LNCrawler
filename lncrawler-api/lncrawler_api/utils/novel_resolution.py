from collections.abc import Iterable
from typing import TYPE_CHECKING

from django.http import Http404

if TYPE_CHECKING:
    from ..models.chapter_models import Chapter
    from ..models.novels_models import Novel
    from ..models.sources_models import NovelFromSource
from django.shortcuts import get_object_or_404


def resolve_novel_slug(novel_slug: str, related: Iterable[str] = ()) -> Novel:
    """
    Return the ``Novel`` for a slug, following a merge alias when the slug was
    superseded by a merge.

    Novel detail, source, chapter and comment endpoints all start from the
    novel slug in the URL. Resolving aliases here keeps old bookmarks working
    after two novels are merged. ``related`` names relations to load with the
    novel (``select_related``), so a page that reads them makes no extra query.
    Raises ``Http404`` when neither a novel nor an alias matches, mirroring
    ``get_object_or_404``.
    """
    from ..models import Novel, NovelAlias

    novel = Novel.objects.select_related(*related).filter(slug=novel_slug).first()
    if novel is not None:
        return novel

    alias = (
        NovelAlias.objects.filter(slug=novel_slug)
        .select_related("novel", *(f"novel__{name}" for name in related))
        .first()
    )
    if alias is not None:
        return alias.novel

    raise Http404(f"No novel found matching '{novel_slug}'.")


def get_source_or_404(novel: Novel, source_slug: str) -> NovelFromSource:
    """The source of ``novel`` with this slug, or ``Http404``. Its external source is loaded with it."""
    return get_object_or_404(
        novel.sources.select_related("external_source"),  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        source_slug=source_slug,  # ty: ignore[missing-attribute] -- reverse-FK manager from NovelFromSource.novel related_name
    )


def get_chapter_or_404(source: NovelFromSource, chapter_number: int) -> Chapter:
    """The chapter of ``source`` with this chapter id, or ``Http404``."""
    return get_object_or_404(source.chapters, chapter_id=chapter_number)  # ty: ignore[missing-attribute] -- reverse-FK manager from Chapter.novel_from_source related_name
