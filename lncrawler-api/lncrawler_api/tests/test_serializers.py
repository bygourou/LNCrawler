"""Tests for serializer profiles and query counts."""

from collections.abc import Iterable
from typing import Any, ClassVar, cast

from django.core.cache import cache
from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    Novel,
    NovelFromSource,
    NovelRating,
    ReadingHistory,
    WeeklySourceView,
)
from lncrawler_api.services.novel_naming import refresh_naming
from lncrawler_api.tests.helpers import make_novel, payload


class SerializerProfileTests(TestCase):
    """One serializer per model, several profiles: each profile must emit the
    same fields the old per-view classes did, and excluded fields (and their
    queries) must never run."""

    NOVEL_FIELDS: ClassVar[dict[str, list[str]]] = {
        "card": [
            "id",
            "slug",
            "avg_rating",
            "rating_count",
            "total_views",
            "weekly_views",
            "suggested_source",
            "languages",
            "is_adult",
            "is_bookmarked",
            "comment_count",
            "reading_history",
            "reading_source",
            "is_dmca",
            "created_at",
        ],
        "detail": [
            "id",
            "slug",
            "sources",
            "avg_rating",
            "rating_count",
            "user_rating",
            "total_views",
            "weekly_views",
            "suggested_source",
            "is_adult",
            "is_bookmarked",
            "comment_count",
            "reading_history",
            "reading_source",
            "similar_novels",
            "reading_lists",
            "is_dmca",
        ],
        "library": [
            "id",
            "slug",
            "is_adult",
            "is_dmca",
            "is_bookmarked",
            "bookmark_id",
            "note",
            "folder",
            "folder_name",
            "user_rating",
            "suggested_source",
            "reading_source",
            "reading_history",
        ],
    }

    SOURCE_FIELDS: ClassVar[dict[str, list[str]]] = {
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
    }

    def setUp(self) -> None:
        # Similar-novel fallbacks are cached; start every test from a cold cache.
        cache.clear()

    def test_novel_profiles_match_legacy_field_sets(self) -> None:
        from lncrawler_api.serializers import NovelSerializer

        for profile, expected in self.NOVEL_FIELDS.items():
            self.assertEqual(
                list(NovelSerializer(profile=profile).fields), expected, profile
            )

    def test_source_profiles_match_legacy_field_sets(self) -> None:
        from lncrawler_api.serializers import NovelSourceSerializer

        for profile, expected in self.SOURCE_FIELDS.items():
            self.assertEqual(
                list(NovelSourceSerializer(profile=profile).fields), expected, profile
            )

    def test_other_serializer_profiles_match_expected_field_sets(self) -> None:
        """Every merged serializer exposes the same fields its split classes
        used to, through a named profile."""
        from lncrawler_api.serializers import (
            ChapterSerializer,
            CommentSerializer,
            ReadingHistorySerializer,
            ReadingListSerializer,
            ReviewSerializer,
            UserSerializer,
        )

        base_comment = [
            "id",
            "author_name",
            "message",
            "contains_spoiler",
            "created_at",
            "upvotes",
            "downvotes",
            "vote_score",
            "user",
            "replies",
            "user_vote",
        ]
        cases = {
            ChapterSerializer: {
                "card": [
                    "id",
                    "chapter_id",
                    "number",
                    "title",
                    "display_title",
                    "url",
                    "volume",
                    "volume_title",
                    "has_content",
                ],
                "content": [
                    "id",
                    "chapter_id",
                    "number",
                    "title",
                    "display_title",
                    "url",
                    "novel_title",
                    "novel_id",
                    "novel_slug",
                    "source_id",
                    "source_name",
                    "source_slug",
                    "language",
                    "body",
                    "prev_chapter",
                    "next_chapter",
                    "next_chapter_number",
                    "prev_chapter_id",
                    "next_chapter_id",
                    "images_path",
                    "source_overview_image_url",
                    "comment_count",
                    "top_comment",
                ],
                "unavailable": [
                    "chapter_id",
                    "number",
                    "title",
                    "display_title",
                    "novel_title",
                    "prev_chapter",
                    "next_chapter",
                ],
            },
            ReadingHistorySerializer: {
                "card": ["id", "current_chapter", "position", "last_read_at"],
                "library": [
                    "source_slug",
                    "source_name",
                    "current_chapter",
                    "position",
                    "unread_chapters",
                    "source_latest_chapter",
                    "resume",
                ],
                "detail": [
                    "id",
                    "novel_slug",
                    "source_slug",
                    "source_name",
                    "current_chapter",
                    "position",
                    "last_read_at",
                    "resume",
                    "unread_chapters",
                    "source_latest_chapter",
                ],
            },
            ReadingListSerializer: {
                "card": [
                    "id",
                    "title",
                    "description",
                    "is_public",
                    "user",
                    "user_role",
                    "collaborators",
                    "items_count",
                    "created_at",
                    "updated_at",
                    "first_item",
                    "items_ids",
                ],
                "detail": [
                    "id",
                    "title",
                    "description",
                    "is_public",
                    "user",
                    "user_role",
                    "collaborators",
                    "items",
                    "created_at",
                    "updated_at",
                ],
            },
            CommentSerializer: {
                "novel": base_comment + ["type", "edited"],
                "chapter": base_comment
                + [
                    "type",
                    "chapter_display_title",
                    "chapter_id",
                    "source_name",
                    "source_slug",
                    "edited",
                ],
                "profile": base_comment
                + [
                    "target_type",
                    "target_title",
                    "target_slug",
                    "target_novel_slug",
                    "target_source_slug",
                    "target_chapter_number",
                ],
            },
            ReviewSerializer: {
                "card": [
                    "id",
                    "novel_title",
                    "novel_slug",
                    "user",
                    "title",
                    "content",
                    "rating",
                    "created_at",
                ],
                "detail": [
                    "id",
                    "novel_title",
                    "novel_slug",
                    "user",
                    "title",
                    "content",
                    "rating",
                    "created_at",
                    "updated_at",
                    "reaction_count",
                    "reactions",
                    "current_user_reaction",
                ],
            },
            UserSerializer: {
                "me": [
                    "id",
                    "username",
                    "email",
                    "profile_pic",
                    "banner",
                    "bio",
                    "social_links",
                    "privacy_settings",
                    "date_joined",
                    "last_login",
                    "chapters_read_count",
                    "chapters_not_read_yet_count",
                    "preferred_ui_language",
                    "preferred_languages",
                    "language_filter_enabled",
                    "discoverable",
                    "show_r18",
                    "pinned_novels",
                ],
                "compact": ["id", "username", "profile_pic"],
                "public": [
                    "id",
                    "username",
                    "profile_pic",
                    "banner",
                    "bio",
                    "date_joined",
                    "social_links",
                    "friendship_status",
                    "friendship_id",
                    "friend_count",
                    "visibility",
                    "pinned_novels",
                    "stats",
                    "currently_reading",
                    "top_genres",
                    "recent_reads",
                ],
            },
        }

        for serializer_class, profiles in cases.items():
            for profile, expected in profiles.items():
                self.assertEqual(
                    list(serializer_class(profile=profile).fields),
                    expected,
                    f"{serializer_class.__name__}:{profile}",
                )

    def test_unknown_profile_is_rejected(self) -> None:
        from lncrawler_api.serializers import NovelSerializer

        with self.assertRaises(ValueError):
            NovelSerializer(profile="nope")

    def test_chapter_neighbour_ids_expose_unavailable_gap(self) -> None:
        """With chapters [6 available, 7 unavailable, 8 available], the content
        payload reports the *immediate* neighbour (7) separately from the next
        *available* chapter (8), so the reader can detect the gap."""
        from lncrawler_api.serializers import ChapterSerializer

        novel = self._make_novel(1)
        source = novel.sources.first()
        assert source is not None
        for chapter_id, has_content in [(6, True), (7, False), (8, True)]:
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=chapter_id,
                url=f"http://site/1/{chapter_id}",
                title=f"Chapter {chapter_id}",
                has_content=has_content,
            )

        chapter_6 = ChapterSerializer(
            source.chapters.get(chapter_id=6), profile="content"
        ).data
        self.assertEqual(chapter_6["next_chapter"], 8)
        self.assertEqual(chapter_6["next_chapter_id"], 7)

        unavailable = ChapterSerializer(
            source.chapters.get(chapter_id=7), profile="unavailable"
        ).data
        self.assertEqual(unavailable["prev_chapter"], 6)
        self.assertEqual(unavailable["next_chapter"], 8)

    def test_next_chapter_number_is_the_number_the_list_shows(self) -> None:
        """The end-of-chapter block labels its next link with the number readers see:
        a v3 row's stored number, a v2 row's position, and None at the end of a source."""
        from decimal import Decimal

        from lncrawler_api.serializers import ChapterSerializer

        def add_chapters(
            index: int, chapters: Iterable[tuple[int, Any, bool]]
        ) -> NovelFromSource:
            source = self._make_novel(index).sources.first()
            assert source is not None
            assert source is not None
            for chapter_id, number, has_content in chapters:
                Chapter.objects.create(
                    novel_from_source=source,
                    chapter_id=chapter_id,
                    url=f"http://site/{index}/{chapter_id}",
                    title=f"Chapter {chapter_id}",
                    number=number,
                    has_content=has_content,
                )
            return source

        def next_number(chapter: Chapter) -> Any:
            return ChapterSerializer(chapter, profile="content").data[
                "next_chapter_number"
            ]

        # A v3 next chapter: its number (2.5), not its position (2).
        v3 = add_chapters(
            1, [(1, None, True), (2, Decimal("2.50"), True), (3, None, False)]
        )
        self.assertEqual(next_number(v3.chapters.get(chapter_id=1)), 2.5)
        # A v2 next chapter: no stored number, so the position it sits at.
        v2 = add_chapters(2, [(1, None, True), (5, None, True)])
        self.assertEqual(next_number(v2.chapters.get(chapter_id=1)), 5)
        # Nothing available follows the last chapter with content: chapter 3 exists but is
        # empty, so the reader has no next link to label.
        self.assertIsNone(next_number(v3.chapters.get(chapter_id=2)))

    def test_the_unavailable_profile_reports_the_number_readers_see(self) -> None:
        """The 404 interstitial must print a position: a v3 row's stored ``number`` it is,
        and a v2 row's position when the row has none."""
        from decimal import Decimal

        from lncrawler_api.serializers import ChapterSerializer

        novel = self._make_novel(1)
        source = novel.sources.first()
        assert source is not None
        numbered = Chapter.objects.create(
            novel_from_source=source,
            chapter_id=3,
            url="http://site/1/3",
            title="Numbered",
            number=Decimal("3.50"),
            has_content=False,
        )
        positional = Chapter.objects.create(
            novel_from_source=source,
            chapter_id=7,
            url="http://site/1/7",
            title="Positioned",
            has_content=False,
        )

        self.assertEqual(
            ChapterSerializer(numbered, profile="unavailable").data["number"], 3.5
        )
        self.assertEqual(
            ChapterSerializer(positional, profile="unavailable").data["number"], 7
        )

    def test_library_user_rating_reads_bookmark_without_query(self) -> None:
        """The library profile's ``user_rating`` is the pre-annotated owner
        rating on the attached bookmark; it must never hit the ratings table
        (one query per bookmark otherwise)."""
        from types import SimpleNamespace

        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from lncrawler_api.serializers import NovelSerializer

        novel = self._make_novel(1)
        cast(Any, novel).library_bookmark = SimpleNamespace(owner_rating=5)

        shown = NovelSerializer(
            novel,
            profile="library",
            context={"request": None, "show_ratings": True},
        )
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(shown.get_user_rating(novel), 5)
        self.assertEqual(len(captured), 0)

        hidden = NovelSerializer(
            novel,
            profile="library",
            context={"request": None, "show_ratings": False},
        )
        self.assertIsNone(hidden.get_user_rating(novel))

    def test_library_progress_fails_closed_without_a_prefetch(self) -> None:
        """Without the view's progress prefetch a library item shows no progress, and its serializer never
        queries the request user's history (a per-row query that would leak or cost)."""
        from types import SimpleNamespace

        from django.contrib.auth import get_user_model
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from lncrawler_api.models import ReadingHistory
        from lncrawler_api.serializers import NovelSerializer

        user = get_user_model().objects.create_user(username="failclosed", password="x")
        novel = self._make_novel(1)

        with CaptureQueriesContext(connection) as captured:
            data = NovelSerializer(
                novel,
                profile="library",
                context={"request": SimpleNamespace(user=user)},
            ).data

        self.assertIsNone(data["reading_history"])
        self.assertIsNone(data["reading_source"])
        history_table = ReadingHistory._meta.db_table
        self.assertFalse(any(history_table in query["sql"] for query in captured))

    def _make_novel(self, index: int) -> Novel:
        novel = Novel.objects.create(slug=f"novel-{index}", novel_path=f"n{index}")
        source = NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(source_name=f"site-{index}"),
            title=f"Source {index}",
            source_url=f"http://site/{index}",
            source_slug=f"site-{index}",
            language="en",
            synopsis="A long synopsis",
        )
        NovelRating.objects.create(novel=novel, ip_address="1.1.1.1", rating=4)
        WeeklySourceView.objects.create(
            source=source, day=timezone.localdate(), views=3
        )
        refresh_naming(novel)
        return novel

    def _list_queries(self, queryset: QuerySet[Novel, Novel]) -> int:
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from lncrawler_api.serializers import NovelSerializer

        with CaptureQueriesContext(connection) as captured:
            _ = NovelSerializer(queryset, many=True, context={"request": None}).data
        return len(captured)

    def test_list_profile_query_count_is_flat(self) -> None:
        """Serializing 2 vs 4 novels must cost the same: any growth is an N+1."""
        from lncrawler_api.utils.query_helpers import novel_queryset

        for index in range(4):
            self._make_novel(index)
        queryset = novel_queryset(Novel.objects.all().order_by("slug"), None)
        self.assertEqual(
            self._list_queries(queryset[:2]),
            self._list_queries(queryset[:4]),
        )

    def test_unread_chapters_reads_prefetched_annotation(self) -> None:
        """A prefetched history must answer ``unread_chapters`` from the
        annotation, not one COUNT per row (the N+1 the prefetch removes).
        Note ``resume``/``source_latest_chapter`` remain per-row."""
        from django.contrib.auth import get_user_model
        from django.test.utils import CaptureQueriesContext

        from lncrawler_api.serializers import ReadingHistorySerializer
        from lncrawler_api.utils.query_helpers import novel_queryset

        user = get_user_model().objects.create_user(username="reader", password="x")
        novel = self._make_novel(1)
        source = novel.sources.first()
        assert source is not None
        read = Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://site/1",
            title="C1",
        )
        for chapter_id in (2, 3):
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=chapter_id,
                url=f"http://site/{chapter_id}",
                title=f"C{chapter_id}",
                has_content=True,
            )
        ReadingHistory.objects.create(
            user=user,
            novel=novel,
            source=source,
            current_chapter=read,
        )

        prefetched = novel_queryset(Novel.objects.filter(pk=novel.pk), user).get()
        history = cast(Any, prefetched).user_histories[0]

        with CaptureQueriesContext(connection) as captured:
            value = ReadingHistorySerializer().get_unread_chapters(history)
        self.assertEqual(value, 2)
        self.assertEqual(len(captured), 0)

    def test_card_profile_serializes_without_extra_queries(self) -> None:
        """With the card fields annotated, serializing a source card must not
        touch the chapter/volume tables (the old detail-only fallbacks)."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from lncrawler_api.serializers import NovelSourceSerializer
        from lncrawler_api.utils.query_helpers import sources_queryset

        self._make_novel(1)
        source = sources_queryset().first()
        with CaptureQueriesContext(connection) as captured:
            _ = NovelSourceSerializer(source, profile="card").data
        self.assertEqual(len(captured), 0)

    def test_available_chapters_count_only_counts_content(self) -> None:
        """``available_chapters_count`` must exclude chapters without content
        while ``chapters_count`` keeps the total (the source page shows 25/500),
        both on the stored source row and on a queryset-loaded one."""
        from lncrawler_api.serializers import NovelSourceSerializer
        from lncrawler_api.services.chapter_stats import refresh_chapter_stats
        from lncrawler_api.utils.query_helpers import sources_queryset

        source = self._make_novel(1).sources.first()
        assert source is not None
        for chapter_id, has_content in ((1, True), (2, False), (3, True)):
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=chapter_id,
                url=f"http://site/{chapter_id}",
                title=f"C{chapter_id}",
                has_content=has_content,
            )
        refresh_chapter_stats([source.pk])
        source.refresh_from_db()

        plain = NovelSourceSerializer(source, profile="card").data
        self.assertEqual(plain["chapters_count"], 3)
        self.assertEqual(plain["available_chapters_count"], 2)

        loaded = NovelSourceSerializer(
            sources_queryset().get(pk=source.pk), profile="card"
        ).data
        self.assertEqual(loaded["chapters_count"], 3)
        self.assertEqual(loaded["available_chapters_count"], 2)

    def test_novel_detail_endpoint_serializes_nested_sources(self) -> None:
        novel = self._make_novel(1)
        response = self.client.get(
            reverse("novel_detail_by_slug", kwargs={"novel_slug": novel.slug})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(len(payload(response)["sources"]), 1)

    def test_similar_novels_fallback_prefers_source_backed_novels(self) -> None:
        # A source-less novel's summed views are NULL, which sorts first on a
        # Postgres DESC, so it used to be recommended ahead of real novels and
        # rendered as a broken card (no suggested_source -> no cover).
        from lncrawler_api.serializers import NovelSerializer

        target = make_novel(title="Target", slug="target", novel_path="t")
        for index in range(3):
            self._make_novel(index).sources.update(total_views=10)
        make_novel(title="No Source", slug="no-source", novel_path="ns")
        from lncrawler_api.services.novel_rankings import refresh_novel_rankings

        refresh_novel_rankings()

        from lncrawler_api.utils.query_helpers import novel_queryset

        detail = novel_queryset(
            Novel.objects.filter(pk=target.pk), profile="detail"
        ).get()
        data = NovelSerializer(detail, profile="detail", context={"request": None}).data
        titles = [item["suggested_source"]["title"] for item in data["similar_novels"]]
        self.assertEqual(titles[-1], "No Source")
        self.assertTrue(
            all(item["suggested_source"] for item in data["similar_novels"][:3])
        )

    def test_source_detail_endpoint_serves_full_detail_profile(self) -> None:
        self._make_novel(1)
        response = self.client.get(
            reverse(
                "source_detail",
                kwargs={"novel_slug": "novel-1", "source_slug": "site-1"},
            )
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["synopsis"], "A long synopsis")
        self.assertIn("first_available_chapter", payload(response))

    def test_source_detail_embeds_novel_detail(self) -> None:
        """The source response carries the novel detail (with lightweight
        summary sources) so the page no longer needs a second request."""
        self._make_novel(1)
        response = self.client.get(
            reverse(
                "source_detail",
                kwargs={"novel_slug": "novel-1", "source_slug": "site-1"},
            )
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["novel"]["slug"], "novel-1")
        self.assertEqual(len(payload(response)["novel"]["sources"]), 1)
        self.assertNotIn("synopsis", payload(response)["novel"]["sources"][0])

    def test_novel_detail_nested_sources_keep_viewer_vote(self) -> None:
        """The summary profile reports the viewer's own vote, so a regression
        in get_user_vote's profile guard silently drops the highlight."""
        from lncrawler_api.models import SourceVote

        novel = self._make_novel(1)
        SourceVote.objects.create(
            source=cast(NovelFromSource, novel.sources.first()),
            ip_address="127.0.0.1",
            vote_type="up",
        )
        response = self.client.get(
            reverse("novel_detail_by_slug", kwargs={"novel_slug": novel.slug})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["sources"][0]["user_vote"], "up")

    def test_summary_sources_serialize_without_per_source_queries(self) -> None:
        """Serializing more summary sources must cost the same: any growth is
        an N+1 the summary prefetch failed to collapse."""
        from django.test.utils import CaptureQueriesContext

        from lncrawler_api.serializers import NovelSourceSerializer
        from lncrawler_api.utils.query_helpers import sources_queryset

        novel = self._make_novel(0)
        for index in range(3):
            NovelFromSource.objects.create(
                novel=novel,
                external_source=ExternalSource.objects.create(
                    source_name=f"extra-{index}"
                ),
                title=f"Extra {index}",
                source_url=f"http://extra/{index}",
                source_slug=f"extra-{index}",
                language="en",
            )
        queryset = sources_queryset("summary", ip="127.0.0.1").filter(novel=novel)

        # The summary profile's user_vote must come from the prefetch, not a
        # per-source query. With a bare request context a dropped prefetch
        # would silently fall back to a query per source, so assert the to_attr
        # is warm rather than trusting the flat count alone.
        self.assertTrue(all(hasattr(s, "user_votes") for s in queryset))

        def count(number: int) -> int:
            with CaptureQueriesContext(connection) as captured:
                _ = NovelSourceSerializer(
                    queryset[:number],
                    many=True,
                    context={"request": None},
                    profile="summary",
                ).data
            return len(captured)

        self.assertEqual(count(2), count(4))

    def test_suggested_source_breaks_vote_ties_by_content_chapters(self) -> None:
        """Two equally-voted sources: the one with more chapters that actually
        have content wins, so the card isn't pointed at an empty source."""
        from lncrawler_api.serializers import NovelSerializer

        novel = make_novel(title="Tie", slug="tie", novel_path="tie")
        weak = NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(source_name="weak"),
            title="Weak",
            source_url="http://weak/1",
            source_slug="weak",
            language="en",
            upvotes=2,
            downvotes=0,
        )
        strong = NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(source_name="strong"),
            title="Strong",
            source_url="http://strong/1",
            source_slug="strong",
            language="en",
            upvotes=2,
            downvotes=0,
        )
        for chapter_id, has_content in ((1, True), (2, False)):
            Chapter.objects.create(
                novel_from_source=weak,
                chapter_id=chapter_id,
                url=f"http://weak/{chapter_id}",
                title=f"c{chapter_id}",
                has_content=has_content,
            )
        for chapter_id in range(1, 4):
            Chapter.objects.create(
                novel_from_source=strong,
                chapter_id=chapter_id,
                url=f"http://strong/{chapter_id}",
                title=f"c{chapter_id}",
                has_content=True,
            )

        from lncrawler_api.utils.query_helpers import novel_queryset

        data = NovelSerializer(
            novel_queryset(Novel.objects.filter(pk=novel.pk)).get(),
            context={"request": None},
        ).data
        self.assertEqual(data["suggested_source"]["source_slug"], "strong")

    def test_unread_chapters_counts_only_content_after_current(self) -> None:
        from django.contrib.auth import get_user_model

        from lncrawler_api.serializers import ReadingHistorySerializer

        novel = self._make_novel(1)
        source = novel.sources.first()
        assert source is not None
        chapters = {}
        for chapter_id, has_content in ((1, True), (2, False), (3, True), (4, False)):
            chapters[chapter_id] = Chapter.objects.create(
                novel_from_source=source,
                chapter_id=chapter_id,
                url=f"http://site/{chapter_id}",
                title=f"C{chapter_id}",
                has_content=has_content,
            )
        user = get_user_model().objects.create_user(username="reader", password="x")
        history = ReadingHistory.objects.create(
            user=user,
            novel=novel,
            source=source,
            current_chapter=chapters[1],
        )

        data = ReadingHistorySerializer(history, profile="detail").data
        # Only chapter 3 has content after chapter 1 (2 and 4 are gaps).
        self.assertEqual(data["unread_chapters"], 1)

    def test_unread_chapters_is_none_without_current_chapter(self) -> None:
        from django.contrib.auth import get_user_model

        from lncrawler_api.serializers import ReadingHistorySerializer

        novel = self._make_novel(1)
        user = get_user_model().objects.create_user(username="reader2", password="x")
        history = ReadingHistory.objects.create(
            user=user,
            novel=novel,
            source=cast(NovelFromSource, novel.sources.first()),
        )

        data = ReadingHistorySerializer(history, profile="detail").data
        self.assertIsNone(data["unread_chapters"])


class NovelCardCountersTests(TestCase):
    """The card counters are SQL annotations set by ``novel_queryset``: card and detail read the same numbers,
    the views follow the selected languages, and a novel built without the annotations fails loudly."""

    def _novel(self) -> Novel:
        novel = make_novel(title="Counted", slug="counted", novel_path="counted")
        for language, total_views, views in (("en", 100, 3), ("fr", 7, 5)):
            source = NovelFromSource.objects.create(
                novel=novel,
                external_source=ExternalSource.objects.create(
                    source_name=f"site-{language}"
                ),
                title=f"Source {language}",
                source_url=f"http://site/{language}",
                source_slug=f"site-{language}",
                language=language,
                total_views=total_views,
            )
            WeeklySourceView.objects.create(
                source=source, day=timezone.localdate(), views=views
            )
        return novel

    def _rate(self, novel: Novel, ratings: Iterable[int]) -> None:
        for index, rating in enumerate(ratings):
            NovelRating.objects.create(
                novel=novel, ip_address=f"10.0.0.{index}", rating=rating
            )

    def test_card_and_detail_profiles_read_the_same_counters(self) -> None:
        from lncrawler_api.serializers import NovelSerializer
        from lncrawler_api.utils.query_helpers import novel_queryset

        novel = self._novel()
        # 20 ratings averaging 2.45: the card rounds it to 2.5, the same float round the Python average used.
        self._rate(novel, [2] * 13 + [3] * 5 + [4] * 2)
        for profile in ("card", "detail"):
            loaded = novel_queryset(
                Novel.objects.filter(pk=novel.pk), profile=profile
            ).get()
            data = NovelSerializer(
                loaded, profile=profile, context={"request": None}
            ).data
            self.assertEqual(data["avg_rating"], 2.5, profile)
            self.assertEqual(data["rating_count"], 20, profile)
            self.assertEqual(data["total_views"], 107, profile)
            self.assertEqual(data["weekly_views"], 8, profile)

    def test_unrated_novel_reports_no_average(self) -> None:
        from lncrawler_api.serializers import NovelSerializer
        from lncrawler_api.utils.query_helpers import novel_queryset

        novel = self._novel()
        loaded = novel_queryset(Novel.objects.filter(pk=novel.pk)).get()
        data = NovelSerializer(loaded, context={"request": None}).data
        self.assertIsNone(data["avg_rating"])
        self.assertEqual(data["rating_count"], 0)

    def test_language_scopes_total_and_weekly_views(self) -> None:
        from lncrawler_api.serializers import NovelSerializer
        from lncrawler_api.utils.query_helpers import novel_queryset

        novel = self._novel()
        scoped = novel_queryset(
            Novel.objects.filter(pk=novel.pk), languages=["fr"]
        ).get()
        self.assertEqual(getattr(scoped, "card_total_views", None), 7)
        self.assertEqual(getattr(scoped, "card_weekly_views", None), 5)
        data = NovelSerializer(scoped, context={"request": None}).data
        self.assertEqual(data["total_views"], 7)
        self.assertEqual(data["weekly_views"], 5)

        everything = novel_queryset(Novel.objects.filter(pk=novel.pk)).get()
        self.assertEqual(getattr(everything, "card_total_views", None), 107)
        self.assertEqual(getattr(everything, "card_weekly_views", None), 8)

    def test_counters_fail_loudly_without_the_annotations(self) -> None:
        from lncrawler_api.serializers import NovelSerializer

        novel = self._novel()
        with self.assertRaisesMessage(AttributeError, "card_"):
            _ = NovelSerializer(novel, context={"request": None}).data
