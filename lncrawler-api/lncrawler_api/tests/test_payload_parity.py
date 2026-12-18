"""Parity of the chapter and reading-history payloads with their DRF serializers, the oracles.

For every profile, over fixtures with nulls, a request-less (anonymous) and a request-carrying
(token viewer) context, and the queryset annotations, the payload must match the serializer on
key order, leaf value and leaf Python type, and run the same number of queries.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers

from auth_app.models import CustomUser
from lncrawler_api.models import Chapter, Novel, NovelFromSource, ReadingHistory
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads.chapters import ChapterPayload, ChapterTopCommentPayload
from lncrawler_api.payloads.reading_history import (
    ReadingHistoryPayload,
    ReadingResumePayload,
)
from lncrawler_api.serializers import (
    ChapterSerializer,
    ReadingHistorySerializer,
)
from lncrawler_api.serializers.chapter_serializers import ChapterTopCommentSerializer
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingResumeSerializer,
)
from lncrawler_api.tests.helpers import make_novel
from lncrawler_api.utils.query_helpers import annotate_reading_history


def _canon(value: Any) -> Any:
    """Key order, leaf values and leaf Python types.

    Containers are tagged by kind, not by class: DRF wraps the top-level ``.data`` in
    ``ReturnDict``/``ReturnList``, which the Ninja schemas read exactly like a dict or a list.
    """
    if isinstance(value, Mapping):
        return ("dict", [(key, _canon(item)) for key, item in value.items()])
    if isinstance(value, list):
        return ("list", [_canon(item) for item in value])
    return (type(value), value)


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


# The two contexts a payload is built with: none (anonymous) and a request (token viewer).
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
