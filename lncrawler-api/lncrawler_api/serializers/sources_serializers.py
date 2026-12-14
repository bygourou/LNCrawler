from typing import Any, ClassVar, cast

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from lncrawler_api.models import NovelFromSource
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.source_votes_models import SourceVote
from lncrawler_api.serializers.chapter_serializers import ChapterSerializer
from lncrawler_api.serializers.downloader_serializers import JobSerializer
from lncrawler_api.serializers.fields import LanguagesField
from lncrawler_api.serializers.mixins import ProfileFieldsMixin
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingHistorySerializer,
)
from lncrawler_api.utils import build_media_url, get_client_ip
from lncrawler_api.utils.crawler_registry import has_crawler
from lncrawler_api.utils.query_helpers import reading_history_queryset


class VolumeSummarySerializer(serializers.Serializer[Any]):
    """One volume row of a source's volume listing (id, title, chapter span)."""

    volume_id = serializers.IntegerField(read_only=True)
    title = serializers.CharField(read_only=True)
    start_chapter = serializers.IntegerField(read_only=True, allow_null=True)
    final_chapter = serializers.IntegerField(read_only=True, allow_null=True)
    chapter_count = serializers.IntegerField(read_only=True)


class NovelSourceSerializer(
    ProfileFieldsMixin, serializers.ModelSerializer[NovelFromSource]
):
    """Serializes a novel source through one of four profiles.

    ``card`` is the trimmed payload novel cards read (default), which lets
    ``sources_queryset('card')`` skip the matching prefetches and
    annotations; ``library`` is the few columns a library item shows (and the
    source page's preview of it); ``summary`` is the lighter per-source payload
    the source page's "other sources" list and the novel detail's nested sources
    read; ``detail`` is everything the current source's page needs.
    """

    authors: ClassVar[Any] = serializers.SlugRelatedField(
        many=True, read_only=True, slug_field="name"
    )
    genres = serializers.SerializerMethodField()
    editors: ClassVar[Any] = serializers.SlugRelatedField(
        many=True, read_only=True, slug_field="name"
    )
    translators: ClassVar[Any] = serializers.SlugRelatedField(
        many=True, read_only=True, slug_field="name"
    )
    tags = serializers.SerializerMethodField()
    alternative_titles: ClassVar[Any] = serializers.SlugRelatedField(
        many=True, read_only=True, slug_field="name"
    )
    user_vote = serializers.SerializerMethodField()
    # The novel FK is non-null (CASCADE), so these are always present.
    novel_id = serializers.CharField(source="novel.id", read_only=True)
    novel_slug = serializers.CharField(source="novel.slug", read_only=True)
    novel_title = serializers.SerializerMethodField()
    vote_score = serializers.SerializerMethodField()
    cover_url = serializers.SerializerMethodField()
    cover_min_url = serializers.SerializerMethodField()
    overview_url = serializers.SerializerMethodField()
    latest_available_chapter = serializers.SerializerMethodField(allow_null=True)
    first_available_chapter = serializers.SerializerMethodField(allow_null=True)
    reading_history = serializers.SerializerMethodField(allow_null=True)
    volumes = serializers.SerializerMethodField(allow_null=True)
    source_name = serializers.CharField(
        source="external_source.source_name", read_only=True
    )
    source_slug = serializers.CharField(read_only=True)
    edition = serializers.SerializerMethodField()
    synopsis = serializers.SerializerMethodField()
    has_crawler = serializers.SerializerMethodField()
    is_disabled = serializers.SerializerMethodField()
    is_adult = serializers.SerializerMethodField()
    adult_tags = serializers.SerializerMethodField()

    default_profile = "card"
    field_profiles: ClassVar[dict[str, list[str]]] = {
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

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = NovelFromSource

    def get_edition(self, obj: NovelFromSource) -> str | None:
        # Free-form edition label as stored; null when unknown.
        return obj.edition or None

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

    def get_genres(self, obj: NovelFromSource) -> list[str]:
        # Detail only: the source's tags the vote flagged as genres (is_genre), name-sorted
        # so the payload does not depend on prefetch order.
        return sorted(tag.name for tag in obj.tags.all() if tag.is_genre)

    def get_tags(self, obj: NovelFromSource) -> list[str]:
        # Detail splits the genre tags out into `genres`; every other profile
        # (card above all) keeps the full tag list.
        if self.profile == "detail":
            return [tag.name for tag in obj.tags.all() if not tag.is_genre]
        return [tag.name for tag in obj.tags.all()]

    def get_adult_tags(self, obj: NovelFromSource) -> list[str]:
        # This source's R18 tags, so the source page can say why it is adult.
        # Filtered in Python to reuse the tags prefetch.
        return [tag.name for tag in obj.tags.all() if tag.is_adult]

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

    def get_novel_title(self, obj: NovelFromSource) -> str:
        return obj.title

    def get_vote_score(self, obj: NovelFromSource) -> int:
        return obj.upvotes - obj.downvotes

    def _chapter_card(
        self, chapter: Chapter | None, source: NovelFromSource
    ) -> dict[str, Any] | None:
        if chapter is None:
            return None
        chapter.novel_from_source = (
            source  # its language labels the title; saves a query per card
        )
        return self._child(ChapterSerializer).to_representation(chapter)

    @extend_schema_field(ChapterSerializer)
    def get_latest_available_chapter(
        self, obj: NovelFromSource
    ) -> dict[str, Any] | None:
        # The stored FK; sources_queryset selects it, so this costs no query.
        return self._chapter_card(obj.latest_available_chapter, obj)

    @extend_schema_field(ChapterSerializer)
    def get_first_available_chapter(
        self, obj: NovelFromSource
    ) -> dict[str, Any] | None:
        # Only detail views render this; sources_queryset selects it there only.
        if self.profile != "detail":
            return None
        return self._chapter_card(obj.first_available_chapter, obj)

    @extend_schema_field(ReadingHistorySerializer(profile="detail"))
    def get_reading_history(self, obj: NovelFromSource) -> ReturnDict[str, Any] | None:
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
            return ReadingHistorySerializer(
                history, profile="detail", context=self.context
            ).data
        return None

    @extend_schema_field(VolumeSummarySerializer(many=True))
    def get_volumes(self, obj: NovelFromSource) -> list[dict[str, Any]] | None:
        # Volume listing (id/title) is only needed for the download menu on the
        # detail page; lists skip the extra query.
        if self.profile != "detail":
            return None
        return [
            {
                "volume_id": v.volume_id,
                "title": v.title,
                "start_chapter": v.start_chapter,
                "final_chapter": v.final_chapter,
                "chapter_count": v.chapter_count,
            }
            # sorted() keeps the prefetched cache (no query); .order_by() would
            # clone the manager and discard the prefetch.
            for v in sorted(obj.volumes.all(), key=lambda v: v.volume_id)  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        ]


class SourceDetailSerializer(NovelSourceSerializer):
    """The source page payload: the source detail profile plus its novel.

    The nested novel is the detail-profile novel the view fetched with
    ``novel_queryset`` (the source's own novel relation lacks those
    annotations); the view passes it in the context as ``novel``.
    """

    novel = serializers.SerializerMethodField()

    default_profile = "detail"
    field_profiles: ClassVar[dict[str, list[str]]] = {
        **NovelSourceSerializer.field_profiles,
        "detail": [*NovelSourceSerializer.field_profiles["detail"], "novel"],
    }

    def get_novel(self, obj: NovelFromSource) -> ReturnDict[str, Any]:
        # Imported here: novels_serializers imports this module, so a
        # module-level import of NovelSerializer would be a cycle.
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


class SourceDetailQuerySerializer(serializers.Serializer[Any]):
    languages = LanguagesField()


class VoteOnSourceInputSerializer(serializers.Serializer[Any]):
    vote_type = serializers.ChoiceField(choices=SourceVote.VOTE_CHOICES)


class NovelChaptersBySourceQuerySerializer(serializers.Serializer[Any]):
    # No ``page`` field: whether the client sent one decides if ``around``
    # applies, and the paginator validates ``page``/``page_size`` itself.
    search = serializers.CharField(required=False, default="", allow_blank=True)
    around = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)


class SourceEpubQuerySerializer(serializers.Serializer[Any]):
    volume = serializers.IntegerField(required=False)


class GalleryImageSerializer(serializers.Serializer[Any]):
    """
    Serializes image information for the gallery
    """

    chapter_id = serializers.IntegerField()
    chapter_display_title = serializers.CharField()
    image_url = serializers.CharField()
    image_name = serializers.CharField()


class VoteSummarySerializer(serializers.Serializer[Any]):
    """Vote counts after a vote: the keys both vote endpoints emit."""

    upvotes = serializers.IntegerField(read_only=True)
    downvotes = serializers.IntegerField(read_only=True)
    vote_score = serializers.IntegerField(read_only=True)


class SourceVoteSummarySerializer(VoteSummarySerializer):
    """A source vote's summary: the counts plus the vote just cast."""

    user_vote = serializers.CharField(read_only=True)


class CommentVoteSummarySerializer(VoteSummarySerializer):
    """A comment vote's summary: the counts, the comment's id, and the
    voter's resulting vote (null when voting the same type again removed it)."""

    id = serializers.UUIDField(read_only=True)
    user_vote = serializers.CharField(read_only=True, allow_null=True)


class SourceChaptersExtrasSerializer(serializers.Serializer[Any]):
    """The source a chapter page belongs to, next to the paginated chapters.

    ``page`` is the page this response serves (the ``around`` page when the
    client sent none), so clients never parse next/previous links for it.
    """

    page = serializers.IntegerField()
    novel_id = serializers.CharField()
    novel_title = serializers.CharField()
    novel_slug = serializers.CharField()
    source_id = serializers.CharField()
    source_name = serializers.CharField()
    source_slug = serializers.CharField()
    is_dmca = serializers.BooleanField()
    has_volumes = serializers.BooleanField()
    source_overview_image_url = serializers.CharField(allow_null=True)


class SourceGalleryExtrasSerializer(serializers.Serializer[Any]):
    """The source a gallery page belongs to, next to the paginated images."""

    novel_id = serializers.CharField()
    novel_title = serializers.CharField()
    novel_slug = serializers.CharField()
    source_id = serializers.CharField()
    source_name = serializers.CharField()
    source_slug = serializers.CharField()


class EpubPrepareSerializer(serializers.Serializer[Any]):
    """State of an EPUB build: ready to download, or pending on ``job``."""

    state = serializers.CharField()
    job = JobSerializer(required=False, allow_null=True)
