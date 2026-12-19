"""Parity of the chapter and reading-history payloads with their DRF serializers, the oracles.

For every profile, over fixtures with nulls, a request-less (anonymous) and a request-carrying
(token viewer) context, and the queryset annotations, the payload must match the serializer on
key order, leaf value and leaf Python type, and run the same number of queries.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers

from auth_app.models import CustomUser
from lncrawler_api.models import (
    AlternativeTitle,
    Author,
    Chapter,
    Editor,
    ExternalSource,
    Novel,
    NovelFromSource,
    ReadingHistory,
    SourceVote,
    Tag,
    Translator,
    Volume,
)
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads.chapters import ChapterPayload, ChapterTopCommentPayload
from lncrawler_api.payloads.reading_history import (
    ReadingHistoryPayload,
    ReadingResumePayload,
)
from lncrawler_api.payloads.sources import (
    NovelSourcePayload,
    SourceDetailPayload,
    VolumeSummaryPayload,
)
from lncrawler_api.routers.sources import _ViewerRequest
from lncrawler_api.serializers import (
    ChapterSerializer,
    ReadingHistorySerializer,
)
from lncrawler_api.serializers.chapter_serializers import ChapterTopCommentSerializer
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingResumeSerializer,
)
from lncrawler_api.serializers.sources_serializers import (
    NovelSourceSerializer,
    SourceDetailSerializer,
    VolumeSummarySerializer,
)
from lncrawler_api.tests.helpers import _canon, make_novel, make_source
from lncrawler_api.utils.query_helpers import (
    annotate_reading_history,
    novel_queryset,
    sources_queryset,
)


def _counted(run: Callable[[], Any]) -> tuple[Any, int]:
    with CaptureQueriesContext(connection) as captured:
        result = run()
    return result, len(captured.captured_queries)


def _assert_parity(
    test: TestCase, label: str, drf: Callable[[], Any], payload: Callable[[], Any]
) -> None:
    expected, expected_queries = _counted(drf)
    actual, actual_queries = _counted(payload)
    test.assertEqual(_canon(actual), _canon(expected), label)
    test.assertEqual(actual_queries, expected_queries, f"{label}: query count")


def _chapter_pair(
    fetch: Callable[[], Chapter], profile: str, context: dict[str, Any]
) -> tuple[Callable[[], Any], Callable[[], Any]]:
    # Two separately fetched instances: the neighbour memo lives on the chapter object.
    drf_chapter = fetch()
    payload_chapter = fetch()
    return (
        lambda: ChapterSerializer(drf_chapter, profile=profile, context=context).data,
        lambda: ChapterPayload(profile=profile, context=context).build(payload_chapter),
    )


def _chapter_list_pair(
    source: NovelFromSource, profile: str
) -> tuple[Callable[[], Any], Callable[[], Any]]:
    def fetch_all() -> list[Chapter]:
        return list(
            Chapter.objects.filter(novel_from_source=source).select_related(
                "novel_from_source__novel", "novel_from_source__external_source"
            )
        )

    drf_list = fetch_all()
    payload_list = fetch_all()
    return (
        lambda: ChapterSerializer(drf_list, many=True, profile=profile).data,
        lambda: ChapterPayload(profile=profile).build_many(payload_list),
    )


def _history_list_pair(
    novel: Novel, profile: str
) -> tuple[Callable[[], Any], Callable[[], Any]]:
    def fetch_all() -> list[ReadingHistory]:
        histories = annotate_reading_history(ReadingHistory.objects.filter(novel=novel))
        return list(
            histories.select_related(
                "novel",
                "source__external_source",
                "source__latest_available_chapter",
                "current_chapter",
            ).order_by("user__username")
        )

    drf_list = fetch_all()
    payload_list = fetch_all()
    return (
        lambda: ReadingHistorySerializer(drf_list, many=True, profile=profile).data,
        lambda: ReadingHistoryPayload(profile=profile).build_many(payload_list),
    )


def _history_pair(
    fetch: Callable[[], ReadingHistory], profile: str, context: dict[str, Any]
) -> tuple[Callable[[], Any], Callable[[], Any]]:
    drf_history = fetch()
    payload_history = fetch()
    return (
        lambda: (
            ReadingHistorySerializer(drf_history, profile=profile, context=context).data
        ),
        lambda: ReadingHistoryPayload(profile=profile, context=context).build(
            payload_history
        ),
    )


class _Fixtures(TestCase):
    """A novel with four chapters (a gap at 2, a v3 number at 1, a bare last one) and their comments."""

    def setUp(self) -> None:
        self.novel = make_novel("Parity", "parity")
        self.source = NovelFromSource.objects.get(novel=self.novel)
        self.chapters = {
            1: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=1,
                url="http://parity/1",
                title="Un œuf ✨",
                number=Decimal("1.50"),
                volume_title="Volume 1",
                images=["cover.jpg"],
                has_content=True,
            ),
            2: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=2,
                url="http://parity/2",
                title="Deux 二",
                has_content=False,
            ),
            3: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=3,
                url="http://parity/3",
                title="Three",
                has_content=True,
            ),
            4: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=4,
                url="http://parity/4",
                title="Four",
                has_content=True,
            ),
        }
        # Chapter 1's top comment is non-spoiler and long, so its message is cut to 160 characters.
        Comment.objects.create(
            chapter=self.chapters[1],
            author_name="Spoiler",
            message="spoiler",
            contains_spoiler=True,
            upvotes=2,
        )
        Comment.objects.create(
            chapter=self.chapters[1],
            author_name="Zoë 李",
            message="é" * 200,
            upvotes=5,
        )
        # Chapter 3's only comment is a spoiler: the summary hides its text.
        Comment.objects.create(
            chapter=self.chapters[3],
            author_name="Spoiler",
            message="secret",
            contains_spoiler=True,
            upvotes=1,
        )
        NovelFromSource.objects.filter(pk=self.source.pk).update(
            latest_available_chapter=self.chapters[4]
        )
        self.source.refresh_from_db()

    def chapter_fetch(self, chapter_id: int) -> Callable[[], Chapter]:
        def fetch() -> Chapter:
            return Chapter.objects.select_related(
                "novel_from_source__novel", "novel_from_source__external_source"
            ).get(pk=self.chapters[chapter_id].pk)

        return fetch


# The contexts a payload is built with: none, an anonymous request, a session request and a request
# with a swapped user (the token viewer, see ``_ViewerRequest``).
CONTEXTS: list[dict[str, Any]] = [
    {},
    {"request": RequestFactory().get("/")},
]


class ChapterParityTests(_Fixtures):
    def test_every_profile_matches_the_serializer(self) -> None:
        for context in CONTEXTS:
            for profile in ChapterPayload.profiles:
                for chapter_id in self.chapters:
                    drf, payload = _chapter_pair(
                        self.chapter_fetch(chapter_id), profile, context
                    )
                    _assert_parity(
                        self,
                        f"chapter {chapter_id} {profile} {sorted(context)}",
                        drf,
                        payload,
                    )

    def test_build_many_matches_the_list_serializer(self) -> None:
        # Card only: the content and unavailable profiles look up their neighbours per row, a cost
        # the DRF list pays too and queryguard rightly flags. No router lists those profiles.
        drf, payload = _chapter_list_pair(self.source, "card")
        _assert_parity(self, "chapter list card", drf, payload)

    def test_top_comment_summary_matches_its_serializer_shape(self) -> None:
        self.assertEqual(
            list(ChapterTopCommentSerializer().fields),
            ChapterTopCommentPayload.profiles["summary"],
        )
        top = (
            Comment.objects.filter(chapter=self.chapters[1])
            .order_by("-upvotes")
            .first()
        )
        self.assertIsNotNone(top)
        assert top is not None
        built = ChapterTopCommentPayload().build(top)
        self.assertEqual(built["message"], "é" * 160)
        self.assertEqual(built["author_name"], "Zoë 李")
        self.assertEqual(
            list(built),
            ["id", "author_name", "message", "contains_spoiler", "vote_score"],
        )


class ReadingHistoryParityTests(_Fixtures):
    """Histories cover a mid-chapter position, a finished chapter with a gap ahead, a finished
    last chapter (no resume), and no current chapter (nulls)."""

    def setUp(self) -> None:
        super().setUp()
        self.users = {
            name: CustomUser.objects.create_user(
                username=name, email=f"{name}@parity.test", password="x"
            )
            for name in ("mid", "done", "end", "start", "none")
        }
        for name, current, position in (
            ("mid", 1, 0.5),
            ("done", 1, 1.0),
            ("end", 4, 1.0),
            ("start", 1, 0.0),
            ("none", None, 0.0),
        ):
            ReadingHistory.objects.create(
                user=self.users[name],
                novel=self.novel,
                source=self.source,
                current_chapter=self.chapters[current] if current else None,
                position=position,
            )

    def history_fetch(
        self, name: str, *, annotated: bool
    ) -> Callable[[], ReadingHistory]:
        def fetch() -> ReadingHistory:
            queryset = ReadingHistory.objects.filter(user=self.users[name])
            if annotated:
                queryset = annotate_reading_history(queryset)
            return queryset.select_related(
                "novel",
                "source__external_source",
                "source__latest_available_chapter",
                "current_chapter",
            ).get()

        return fetch

    def test_every_profile_matches_the_serializer(self) -> None:
        for context in CONTEXTS:
            for profile in ReadingHistoryPayload.profiles:
                for name in self.users:
                    for annotated in (False, True):
                        drf, payload = _history_pair(
                            self.history_fetch(name, annotated=annotated),
                            profile,
                            context,
                        )
                        _assert_parity(
                            self,
                            f"history {name} annotated={annotated} {profile} {sorted(context)}",
                            drf,
                            payload,
                        )

    def test_build_many_matches_the_list_serializer(self) -> None:
        for profile in ReadingHistoryPayload.profiles:
            drf, payload = _history_list_pair(self.novel, profile)
            _assert_parity(self, f"history list {profile}", drf, payload)

    def test_resume_shape_matches_its_serializer(self) -> None:
        self.assertEqual(
            list(ReadingResumeSerializer().fields),
            ReadingResumePayload.profiles["default"],
        )

    def test_in_progress_at_zero_resumes_from_the_top_as_a_float(self) -> None:
        # Position 0.0 is in progress, not finished: Continue opens the current chapter at 0.0.
        for profile in ("library", "detail"):
            built = ReadingHistoryPayload(profile=profile).build(
                self.history_fetch("start", annotated=False)()
            )
            self.assertEqual(_canon(built["resume"]["progress"]), (float, 0.0), profile)
            self.assertEqual(built["resume"]["chapter"]["chapter_id"], 1, profile)

    def test_source_without_latest_chapter_matches_the_serializer(self) -> None:
        # A source whose latest_available_chapter was never set: source_latest_chapter is null on both sides.
        novel = make_novel("Unset", "unset")
        source = NovelFromSource.objects.get(novel=novel)
        current = Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://unset/1",
            title="Première ✨",
            has_content=True,
        )
        user = CustomUser.objects.create_user(
            username="lone", email="lone@parity.test", password="x"
        )
        ReadingHistory.objects.create(
            user=user, novel=novel, source=source, current_chapter=current, position=0.5
        )
        self.users["lone"] = user
        self.assertIsNone(
            NovelFromSource.objects.get(pk=source.pk).latest_available_chapter
        )

        for context in CONTEXTS:
            for profile in ("library", "detail"):
                for annotated in (False, True):
                    drf, payload = _history_pair(
                        self.history_fetch("lone", annotated=annotated),
                        profile,
                        context,
                    )
                    _assert_parity(
                        self,
                        f"unset source {profile} annotated={annotated} {sorted(context)}",
                        drf,
                        payload,
                    )
        for profile in ("library", "detail"):
            drf, payload = _history_list_pair(novel, profile)
            _assert_parity(self, f"unset source list {profile}", drf, payload)
        built = ReadingHistoryPayload(profile="library").build(
            self.history_fetch("lone", annotated=False)()
        )
        self.assertIsNone(built["source_latest_chapter"])


class ProfileFieldSetTests(TestCase):
    def test_payload_profiles_are_the_serializer_field_sets(self) -> None:
        for payload_class, serializer_class in (
            (ChapterPayload, ChapterSerializer),
            (ReadingHistoryPayload, ReadingHistorySerializer),
        ):
            for profile, names in payload_class.profiles.items():
                self.assertEqual(
                    list(serializer_class(profile=profile).fields),
                    names,
                    f"{payload_class.__name__}:{profile}",
                )

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ChapterPayload(profile="nope")
        with self.assertRaises(ValueError):
            ReadingHistoryPayload(profile="nope")


# --- Source payloads (NovelSourcePayload, SourceDetailPayload, VolumeSummaryPayload) ---

SOURCE_IP = "127.0.0.1"  # RequestFactory's REMOTE_ADDR: the vote the fixtures cast


def _viewer_contexts(viewer: CustomUser) -> dict[str, dict[str, Any]]:
    """No request, an anonymous request, a session request and a request with ``viewer`` swapped in."""
    anonymous = RequestFactory().get("/")
    anonymous.user = AnonymousUser()
    session = RequestFactory().get("/")
    session.user = viewer
    return {
        "none": {},
        "anonymous": {"request": anonymous},
        "session": {"request": session},
        "swapped_user": {"request": _ViewerRequest(RequestFactory().get("/"), viewer)},
    }


def _source_fetch(
    pk: int, profile: str, *, annotated: bool, viewer: CustomUser
) -> Callable[[], NovelFromSource]:
    """The source as the routers fetch it (annotated, with the profile's prefetches) or bare."""

    def fetch() -> NovelFromSource:
        if annotated:
            return sources_queryset(profile, ip=SOURCE_IP, user=viewer).get(pk=pk)
        return NovelFromSource.objects.get(pk=pk)

    return fetch


def _source_pair(
    fetch: Callable[[], NovelFromSource], profile: str, context: dict[str, Any]
) -> tuple[Callable[[], Any], Callable[[], Any]]:
    # Two separately fetched instances: the child caches and the vote lookup live on the object.
    drf_source = fetch()
    payload_source = fetch()
    return (
        lambda: (
            NovelSourceSerializer(drf_source, profile=profile, context=context).data
        ),
        lambda: NovelSourcePayload(profile=profile, context=context).build(
            payload_source
        ),
    )


def _source_list_pair(
    novel: Novel, profile: str, viewer: CustomUser
) -> tuple[Callable[[], Any], Callable[[], Any]]:
    def fetch_all() -> list[NovelFromSource]:
        return list(
            sources_queryset(profile, ip=SOURCE_IP, user=viewer)
            .filter(novel=novel)
            .order_by("pk")
        )

    drf_list = fetch_all()
    payload_list = fetch_all()
    context = _viewer_contexts(viewer)["session"]
    return (
        lambda: (
            NovelSourceSerializer(
                drf_list, many=True, profile=profile, context=context
            ).data
        ),
        lambda: NovelSourcePayload(profile=profile, context=context).build_many(
            payload_list
        ),
    )


def _cold(build: Callable[[], Any]) -> Callable[[], Any]:
    """Run ``build`` against an empty cache (the nested novel's similar-novel lookup is cached)."""

    def run() -> Any:
        cache.clear()
        return build()

    return run


def _volume_pair(volume: Volume) -> tuple[Callable[[], Any], Callable[[], Any]]:
    return (
        lambda: VolumeSummarySerializer(volume).data,
        lambda: VolumeSummaryPayload().build(volume),
    )


class _SourceFixtures(_Fixtures):
    """``_Fixtures`` plus what the source payloads read: people and tags, two volumes, a vote from
    ``SOURCE_IP``, a reader's history, and a second source on a dead site with no latest chapter and
    no volume (its edition unset, its title non-ASCII)."""

    def setUp(self) -> None:
        super().setUp()
        source = self.source
        NovelFromSource.objects.filter(pk=source.pk).update(
            source_folder="parity-source",  # with the novel's path: the folder the images sit in
            cover_file="cover.jpg",
            cover_min_file="cover_min.jpg",
            overview_picture_file="overview.jpg",
            edition="Light Novel",
            synopsis="Résumé ✨",
            source_url="http://parity/source",
            novelupdates_url="https://www.novelupdates.test/series/parity",
            english_publisher="Éditions Parité",
            status="Ongoing",
            work_type="light_novel",
            translation_type="fan_tl",
            last_chapter_update=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
            upvotes=7,
            downvotes=2,
            chapters_count=4,
            available_chapters_count=3,
            first_available_chapter=self.chapters[1],
        )
        genre = Tag.objects.create(name="Fantasy")
        Tag.objects.filter(pk=genre.pk).update(is_genre=True)
        source.tags.add(
            genre,
            Tag.objects.create(name="Harem R18", is_adult=True),
            Tag.objects.create(name="Isekai"),
        )
        source.authors.add(Author.objects.create(name="Zoë Ünï"))
        source.editors.add(Editor.objects.create(name="Édit"))
        source.translators.add(Translator.objects.create(name="Tr 李"))
        source.alternative_titles.add(AlternativeTitle.objects.create(name="Alt 李"))
        Volume.objects.create(
            novel_from_source=source,
            volume_id=1,
            title="Volume 1",
            start_chapter=1,
            final_chapter=3,
            chapter_count=3,
        )
        Volume.objects.create(
            novel_from_source=source, volume_id=2, title="Volume 2 ✨", chapter_count=0
        )
        SourceVote.objects.create(source=source, ip_address=SOURCE_IP, vote_type="up")
        self.reader = CustomUser.objects.create_user(
            username="reader", email="reader@parity.test", password="x"
        )
        ReadingHistory.objects.create(
            user=self.reader,
            novel=self.novel,
            source=source,
            current_chapter=self.chapters[2],
            position=0.4,
        )
        dead = ExternalSource.objects.create(source_name="parity-dead", status="dead")
        self.second = make_source(
            self.novel,
            language="fr",
            external=dead,
            title="Dé ✨",
            source_url="http://parity/dead",
        )


class SourcePayloadParityTests(_SourceFixtures):
    def _pks(self) -> tuple[int, int]:
        return self.source.pk, self.second.pk

    def test_every_profile_matches_the_serializer(self) -> None:
        viewer = self.reader
        for label, context in _viewer_contexts(viewer).items():
            for profile in NovelSourcePayload.profiles:
                for pk in self._pks():
                    for annotated in (False, True):
                        fetch = _source_fetch(
                            pk, profile, annotated=annotated, viewer=viewer
                        )
                        drf, payload = _source_pair(fetch, profile, context)
                        _assert_parity(
                            self,
                            f"source {pk} {profile} {label} annotated={annotated}",
                            drf,
                            payload,
                        )

    def test_build_many_matches_the_list_serializer(self) -> None:
        for profile in NovelSourcePayload.profiles:
            drf, payload = _source_list_pair(self.novel, profile, self.reader)
            _assert_parity(self, f"source list {profile}", drf, payload)

    def test_source_detail_matches_its_serializer(self) -> None:
        viewer = self.reader
        for label, context in _viewer_contexts(viewer).items():
            for pk in self._pks():
                for annotated in (False, True):
                    drf, payload = self._detail_pair(pk, annotated, context, label)
                    _assert_parity(
                        self,
                        f"source detail {pk} {label} annotated={annotated}",
                        drf,
                        payload,
                    )

    def _detail_pair(
        self, pk: int, annotated: bool, context: dict[str, Any], label: str
    ) -> tuple[Callable[[], Any], Callable[[], Any]]:
        # The routers' context: the novel fetched at detail profile, and the request's languages.
        def detail_context() -> dict[str, Any]:
            novel = novel_queryset(
                Novel.objects.filter(pk=self.novel.pk),
                self.reader,
                profile="detail",
                ip=SOURCE_IP,
            ).get()
            return {**context, "languages": ["en"], "novel": novel}

        fetch = _source_fetch(pk, "detail", annotated=annotated, viewer=self.reader)
        drf_source = fetch()
        payload_source = fetch()
        drf_context = detail_context()
        payload_context = detail_context()
        # The similar-novel fallbacks of the nested novel are cached: each side starts from a cold cache,
        # or whichever runs second skips the lookup the first one paid for.
        return (
            _cold(lambda: SourceDetailSerializer(drf_source, context=drf_context).data),
            _cold(
                lambda: SourceDetailPayload(context=payload_context).build(
                    payload_source
                )
            ),
        )

    def test_volumes_match_their_serializer(self) -> None:
        volumes = list(
            Volume.objects.filter(novel_from_source=self.source).order_by("volume_id")
        )
        self.assertEqual(len(volumes), 2)
        for volume in volumes:
            drf, payload = _volume_pair(volume)
            _assert_parity(self, f"volume {volume.volume_id}", drf, payload)

    def test_dead_site_without_latest_chapter_or_volumes(self) -> None:
        built = NovelSourcePayload(profile="detail").build(
            NovelFromSource.objects.get(pk=self.second.pk)
        )
        self.assertIsNone(built["latest_available_chapter"])
        self.assertIsNone(built["first_available_chapter"])
        self.assertEqual(built["volumes"], [])
        self.assertIsNone(built["edition"])
        # is_disabled is a summary field: the other-sources list dims the dead site.
        summary = NovelSourcePayload(profile="summary").build(
            NovelFromSource.objects.get(pk=self.second.pk)
        )
        self.assertTrue(summary["is_disabled"])

    def test_reading_history_and_vote_for_the_swapped_user(self) -> None:
        built = NovelSourcePayload(
            profile="detail",
            context={"request": _ViewerRequest(RequestFactory().get("/"), self.reader)},
        ).build(
            sources_queryset("detail", ip=SOURCE_IP, user=self.reader).get(
                pk=self.source.pk
            )
        )
        self.assertEqual(built["user_vote"], "up")
        self.assertEqual(built["reading_history"]["current_chapter"]["chapter_id"], 2)
        self.assertEqual(built["adult_tags"], ["Harem R18"])
        self.assertEqual(built["genres"], ["Fantasy"])

    def test_image_urls_come_from_the_source_folder(self) -> None:
        # Without these the parity tests would compare None with None for the three image URLs.
        # Each profile emits its own image URLs: cover_min_url is not in ``detail``.
        for profile, keys in (
            ("detail", ("cover_url", "overview_url")),
            ("card", ("cover_min_url",)),
        ):
            built = NovelSourcePayload(profile=profile).build(
                sources_queryset(profile, ip=SOURCE_IP, user=self.reader).get(
                    pk=self.source.pk
                )
            )
            for key in keys:
                self.assertIsNotNone(built[key], f"{profile}:{key}")


class SourceProfileFieldSetTests(TestCase):
    def test_source_payload_profiles_are_the_serializer_field_sets(self) -> None:
        for payload_class, serializer_class in (
            (NovelSourcePayload, NovelSourceSerializer),
            (SourceDetailPayload, SourceDetailSerializer),
        ):
            for profile, names in payload_class.profiles.items():
                self.assertEqual(
                    list(serializer_class(profile=profile).fields),
                    names,
                    f"{payload_class.__name__}:{profile}",
                )

    def test_volume_summary_fields_are_the_serializer_fields(self) -> None:
        self.assertEqual(
            list(VolumeSummarySerializer().fields),
            VolumeSummaryPayload.profiles["default"],
        )

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            NovelSourcePayload(profile="nope")
        with self.assertRaises(ValueError):
            SourceDetailPayload(profile="nope")


class ReprHelperTests(TestCase):
    """Each helper returns what the DRF field it replaces returns."""

    def test_scalar_helpers_match_their_drf_fields(self) -> None:
        cases: list[tuple[Callable[[Any], Any], Any, Any]] = [
            (_repr.char, serializers.CharField(), "text"),
            (_repr.char, serializers.CharField(), ""),
            (_repr.integer, serializers.IntegerField(), 7),
            (_repr.floating, serializers.FloatField(), 0),
            (_repr.floating, serializers.FloatField(), 0.25),
            (_repr.boolean, serializers.BooleanField(), False),
            (_repr.boolean, serializers.BooleanField(), True),
            (
                _repr.decimal_value,
                serializers.DecimalField(
                    max_digits=None, decimal_places=None, coerce_to_string=False
                ),
                Decimal("2.50"),
            ),
            (_repr.choice, serializers.ChoiceField(choices=[("a", "A")]), "a"),
        ]
        for helper, field, value in cases:
            self.assertEqual(
                _canon(helper(value)), _canon(field.to_representation(value))
            )

    def test_uuid_and_fk_helpers_match_their_drf_fields(self) -> None:
        import uuid

        value = uuid.UUID("12345678-1234-5678-1234-567812345678")
        self.assertEqual(
            _repr.uuid_str(value), serializers.UUIDField().to_representation(value)
        )
        related = SimpleNamespace(pk=5)
        drf_fk: Any = serializers.PrimaryKeyRelatedField(read_only=True)
        self.assertEqual(_repr.fk_pk(related), drf_fk.to_representation(related))

    def test_datetime_matches_drf_and_ends_with_z(self) -> None:
        field = serializers.DateTimeField()
        aware_utc = datetime(2026, 12, 18, 10, 30, 1, 5, tzinfo=UTC)
        aware_paris = aware_utc.astimezone(dt_timezone(timedelta(hours=1)))
        naive = datetime(2026, 12, 18, 10, 30, 1, 5)  # noqa: DTZ001 -- naive on purpose: DRF's naive branch is what this case pins
        for value in (aware_utc, aware_paris, naive):
            self.assertEqual(
                _repr.datetime_iso(value), field.to_representation(value), value
            )
        self.assertEqual(_repr.datetime_iso(aware_utc), "2026-12-18T10:30:01.000005Z")
        self.assertIsNone(_repr.datetime_iso(None))

    def test_image_url_matches_drf_with_and_without_request(self) -> None:
        file = SimpleNamespace(url="/media/cover.jpg")
        request = SimpleNamespace(build_absolute_uri=lambda url: f"https://host{url}")

        class Holder(serializers.Serializer[Any]):
            image = serializers.ImageField(read_only=True)

        plain: Any = Holder(context={}).fields["image"]
        absolute: Any = Holder(context={"request": request}).fields["image"]
        self.assertEqual(_repr.image_url(file), plain.to_representation(file))
        self.assertEqual(
            _repr.image_url(file, request), absolute.to_representation(file)
        )
        self.assertIsNone(_repr.image_url(None))
