"""Source payloads: the novel source (card, preview, library, summary, detail) and the source page.

``NovelSourcePayload`` replaces ``NovelSourceSerializer``; ``SourceDetailPayload`` adds the nested
novel of the source page; ``VolumeSummaryPayload`` is one row of the detail's volume listing. Each
field keeps the value and Python type its DRF field produced, and the parity tests pin them.
"""

from typing import Any, ClassVar, cast

from lncrawler_api.models import NovelFromSource
from lncrawler_api.models.chapter_models import Chapter, Volume
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads.chapters import ChapterPayload
from lncrawler_api.payloads.reading_history import ReadingHistoryPayload
from lncrawler_api.utils import build_media_url, get_client_ip
from lncrawler_api.utils.crawler_registry import has_crawler
from lncrawler_api.utils.query_helpers import reading_history_queryset


class VolumeSummaryPayload(ProfiledPayload[Volume]):
    """One volume row of a source's volume listing (id, title, chapter span)."""

    default_profile = "default"
    profiles: ClassVar[dict[str, list[str]]] = {
        "default": [
            "volume_id",
            "title",
            "start_chapter",
            "final_chapter",
            "chapter_count",
        ],
    }

    def get_volume_id(self, obj: Volume) -> int | None:
        return _repr.integer(obj.volume_id)

    def get_title(self, obj: Volume) -> str | None:
        return _repr.char(obj.title)

    def get_start_chapter(self, obj: Volume) -> int | None:
        return _repr.integer(obj.start_chapter)

    def get_final_chapter(self, obj: Volume) -> int | None:
        return _repr.integer(obj.final_chapter)

    def get_chapter_count(self, obj: Volume) -> int | None:
        return _repr.integer(obj.chapter_count)


class NovelSourcePayload(ProfiledPayload[NovelFromSource]):
    """A novel source through one of five profiles.

    ``card`` is the trimmed payload novel cards read (default), which lets
    ``sources_queryset('card')`` skip the matching prefetches and
    annotations; ``library`` is the few columns a library item shows (and the
    source page's preview of it); ``summary`` is the lighter per-source payload
    the source page's "other sources" list and the novel detail's nested sources
    read; ``detail`` is everything the current source's page needs.
    """

    default_profile = "card"
    profiles: ClassVar[dict[str, list[str]]] = {
        "card": [
            "id",
            "title",
            "source_slug",
            "novel_slug",
            "novel_id",
            "cover_min_url",
            "authors",
            "tags",
            "chapters_count",
            "available_chapters_count",
            "last_chapter_update",
            "latest_available_chapter",
            "is_adult",
            "edition",
        ],
        # Cover thumbnail for reading-list cards: only the blurred/first-item
        # cover the list card needs.
        "preview": ["id", "title", "cover_min_url"],
        # Library cards and their source page preview: no authors/tags/counters.
        # is_adult drives the cover blur before the source page's own fetch lands.
        "library": [
            "title",
            "source_slug",
            "novel_slug",
            "novel_id",
            "cover_min_url",
            "available_chapters_count",
            "latest_available_chapter",
            "is_adult",
        ],
        "detail": [
            "id",
            "title",
            "source_url",
            "source_name",
            "source_slug",
            "edition",
            "authors",
            "tags",
            "genres",
            "work_type",
            "translation_type",
            "language",
            "synopsis",
            "has_crawler",
            "chapters_count",
            "available_chapters_count",
            "volumes",
            "last_chapter_update",
            "upvotes",
            "downvotes",
            "vote_score",
            "user_vote",
            "novel_id",
            "novel_slug",
            "novel_title",
            "cover_url",
            "latest_available_chapter",
            "first_available_chapter",
            "reading_history",
            "overview_url",
            "novelupdates_url",
            "status",
            "editors",
            "translators",
            "alternative_titles",
            "original_publisher",
            "english_publisher",
            "is_adult",
            "adult_tags",
        ],
        # Everything the source page's "other sources" list renders, plus the
        # novel detail's nested source overview. Covers the scalars and the
        # viewer's own vote, but not the heavy per-source detail (synopsis,
        # volumes, editors, reading history).
        "summary": [
            "id",
            "title",
            "source_slug",
            "novel_slug",
            "source_name",
            "edition",
            "cover_min_url",
            "language",
            "chapters_count",
            "available_chapters_count",
            "latest_available_chapter",
            "last_chapter_update",
            "vote_score",
            "user_vote",
            "is_disabled",
        ],
    }

    def get_id(self, obj: NovelFromSource) -> int | None:
        return _repr.integer(obj.id)

    def get_title(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.title)

    def get_source_url(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.source_url)

    def get_source_name(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.external_source.source_name)

    def get_source_slug(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.source_slug)

    def get_novel_id(self, obj: NovelFromSource) -> str | None:
        # The novel FK is non-null (CASCADE), so these are always present.
        return _repr.char(obj.novel.id)

    def get_novel_slug(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.novel.slug)

    def get_novel_title(self, obj: NovelFromSource) -> str:
        return obj.title

    def get_edition(self, obj: NovelFromSource) -> str | None:
        # Free-form edition label as stored; null when unknown.
        return obj.edition or None

    def get_language(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.language)

    def get_work_type(self, obj: NovelFromSource) -> Any:
        return _repr.choice(obj.work_type)

    def get_translation_type(self, obj: NovelFromSource) -> Any:
        return _repr.choice(obj.translation_type)

    def get_status(self, obj: NovelFromSource) -> Any:
        return _repr.choice(obj.status)

    def get_novelupdates_url(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.novelupdates_url)

    def get_original_publisher(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.original_publisher)

    def get_english_publisher(self, obj: NovelFromSource) -> str | None:
        return _repr.char(obj.english_publisher)

    def get_chapters_count(self, obj: NovelFromSource) -> int | None:
        return _repr.integer(obj.chapters_count)

    def get_available_chapters_count(self, obj: NovelFromSource) -> int | None:
        return _repr.integer(obj.available_chapters_count)

    def get_last_chapter_update(self, obj: NovelFromSource) -> str | None:
        return _repr.datetime_iso(obj.last_chapter_update)

    def get_upvotes(self, obj: NovelFromSource) -> int | None:
        return _repr.integer(obj.upvotes)

    def get_downvotes(self, obj: NovelFromSource) -> int | None:
        return _repr.integer(obj.downvotes)

    def get_authors(self, obj: NovelFromSource) -> list[str]:
        return [author.name for author in obj.authors.all()]

    def get_editors(self, obj: NovelFromSource) -> list[str]:
        return [editor.name for editor in obj.editors.all()]

    def get_translators(self, obj: NovelFromSource) -> list[str]:
        return [translator.name for translator in obj.translators.all()]

    def get_alternative_titles(self, obj: NovelFromSource) -> list[str]:
        return [title.name for title in obj.alternative_titles.all()]

    def get_tags(self, obj: NovelFromSource) -> list[str]:
        # Detail splits the genre tags out into `genres`; every other profile
        # (card above all) keeps the full tag list.
        if self.profile == "detail":
            return [tag.name for tag in obj.tags.all() if not tag.is_genre]
        return [tag.name for tag in obj.tags.all()]

    def get_genres(self, obj: NovelFromSource) -> list[str]:
        # Detail only: the source's tags the vote flagged as genres (is_genre), name-sorted
        # so the payload does not depend on prefetch order.
        return sorted(tag.name for tag in obj.tags.all() if tag.is_genre)

    def get_adult_tags(self, obj: NovelFromSource) -> list[str]:
        # This source's R18 tags, so the source page can say why it is adult.
        # Filtered in Python to reuse the tags prefetch.
        return [tag.name for tag in obj.tags.all() if tag.is_adult]

    def get_synopsis(self, obj: NovelFromSource) -> str | None:
        # Synopsis is a large text field; only load it for detail views so list
        # endpoints don't pull every source's synopsis.
        return obj.synopsis if self.profile == "detail" else None

    def get_has_crawler(self, obj: NovelFromSource) -> bool | None:
        # Only detail views show the update button; skip the registry import in
        # list contexts (which don't render it).
        return has_crawler(obj.source_url or "") if self.profile == "detail" else None

    def get_is_disabled(self, obj: NovelFromSource) -> bool:
        # A source whose website is flagged dead or switched off (ExternalSource.status:
        # `dead` = the site is gone, `disabled` = its crawler is turned off); the
        # other-sources list dims both.
        return obj.external_source.status in ("dead", "disabled")

    def get_is_adult(self, obj: NovelFromSource) -> bool:
        # The source payload drives cover blurring, so it reports its novel's flag
        # (Novel.is_adult). The novel is select_related by sources_queryset.
        return obj.novel.is_adult

    def get_cover_url(self, obj: NovelFromSource) -> str | None:
        return build_media_url(obj.cover_path)

    def get_cover_min_url(self, obj: NovelFromSource) -> str | None:
        return build_media_url(obj.cover_min_path)

    def get_overview_url(self, obj: NovelFromSource) -> str | None:
        return build_media_url(obj.overview_picture_path)

    def get_vote_score(self, obj: NovelFromSource) -> int:
        return obj.upvotes - obj.downvotes

    def get_user_vote(self, obj: NovelFromSource) -> str | None:
        # Only detail and summary views show the current user's vote; skipping
        # the lookup in list contexts removes one query per source.
        if self.profile not in ("detail", "summary"):
            return None
        # Detailed querysets prefetch the viewer's votes for the whole page.
        if hasattr(obj, "user_votes"):
            votes = cast(list[Any], obj.user_votes)
            return votes[0].vote_type if votes else None
        request = self.context.get("request")
        if not request:
            return None

        client_ip = get_client_ip(request)
        if not client_ip:
            return None

        try:
            vote = obj.votes.filter(ip_address=client_ip).first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            return vote.vote_type if vote else None
        except Exception:  # noqa: BLE001 -- a failed vote lookup must degrade to 'no vote', never break the payload
            return None

    def _chapter_card(
        self, chapter: Chapter | None, source: NovelFromSource
    ) -> dict[str, Any] | None:
        if chapter is None:
            return None
        chapter.novel_from_source = (
            source  # its language labels the title; saves a query per card
        )
        return self.child(ChapterPayload).build(chapter)

    def get_latest_available_chapter(
        self, obj: NovelFromSource
    ) -> dict[str, Any] | None:
        # The stored FK; sources_queryset selects it, so this costs no query.
        return self._chapter_card(obj.latest_available_chapter, obj)

    def get_first_available_chapter(
        self, obj: NovelFromSource
    ) -> dict[str, Any] | None:
        # Only detail views render this; sources_queryset selects it there only.
        if self.profile != "detail":
            return None
        return self._chapter_card(obj.first_available_chapter, obj)

    def get_reading_history(self, obj: NovelFromSource) -> dict[str, Any] | None:
        """Return the current user's reading position in this novel, whichever of its sources it was read from"""
        # Card views use the novel-level reading_source instead.
        if self.profile != "detail":
            return None
        if hasattr(obj.novel, "user_novel_history"):
            histories = cast(list[Any], obj.novel.user_novel_history)
            history = histories[0] if histories else None
        else:
            request = self.context.get("request")
            history = None
            if request and request.user.is_authenticated:
                history = (
                    reading_history_queryset(request.user, "detail")
                    .filter(novel=obj.novel)
                    .first()
                )
        if history and history.current_chapter:
            return self.child(ReadingHistoryPayload, profile="detail").build(history)
        return None

    def get_volumes(self, obj: NovelFromSource) -> list[dict[str, Any]] | None:
        # Volume listing (id/title) is only needed for the download menu on the
        # detail page; lists skip the extra query.
        if self.profile != "detail":
            return None
        # sorted() keeps the prefetched cache (no query); .order_by() would
        # clone the manager and discard the prefetch.
        volumes = sorted(obj.volumes.all(), key=lambda v: v.volume_id)  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        return self.child(VolumeSummaryPayload).build_many(volumes)


class SourceDetailPayload(NovelSourcePayload):
    """The source page payload: the source detail profile plus its novel.

    The nested novel is the detail-profile novel the view fetched with
    ``novel_queryset`` (the source's own novel relation lacks those
    annotations); the view passes it in the context as ``novel``.
    """

    default_profile = "detail"
    profiles: ClassVar[dict[str, list[str]]] = {
        **NovelSourcePayload.profiles,
        "detail": [*NovelSourcePayload.profiles["detail"], "novel"],
    }

    def get_novel(self, obj: NovelFromSource) -> dict[str, Any]:
        # Still rendered by the DRF NovelSerializer until the novel payloads move (step P-C).
        # Imported here: novels_serializers imports this module's sibling, so a module-level
        # import would be a cycle.
        from lncrawler_api.serializers.novels_serializers import NovelSerializer

        novel = self.context.get("novel") or obj.novel
        return NovelSerializer(
            novel,
            context={
                "request": self.context.get("request"),
                "languages": self.context.get("languages"),
            },
            profile="detail",
        ).data
