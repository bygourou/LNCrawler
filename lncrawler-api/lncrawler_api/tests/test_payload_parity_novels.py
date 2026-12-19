"""Novel and reading-list payloads must render what the DRF serializers rendered, and run the same queries.

The DRF ``NovelSerializer``, ``SimilarNovelSerializer``, ``ReadingHistoryListItemSerializer``,
``ReadingListSerializer``, ``ReadingListItemSerializer``, ``ReadingListPreviewItemSerializer`` and
``ReadingListCollaboratorSerializer`` are the oracles. Every profile is compared over fixtures that cover
nulls (a novel with no sources, a source with no cover, a novel with no rating, an empty and a private list),
non-ASCII titles, an adult novel, and the viewers the routers pass: none, anonymous, session and token
(swapped) users, including a collaborator. ``_canon`` compares key order, values and leaf types, and each
pair must run the same number of queries on separately fetched objects.
"""

from collections.abc import Callable
from functools import partial
from typing import Any, cast

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.db.models import QuerySet
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from auth_app.models import CustomUser
from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    Novel,
    NovelBookmark,
    NovelFromSource,
    NovelRating,
    NovelSimilarity,
    ReadingHistory,
    WeeklySourceView,
)
from lncrawler_api.models.users_models import (
    LibraryFolder,
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads.novels import (
    NovelPayload,
    ReadingHistoryListItemPayload,
    SimilarNovelPayload,
)
from lncrawler_api.payloads.reading_lists import (
    ReadingListCollaboratorPayload,
    ReadingListItemPayload,
    ReadingListPayload,
    ReadingListPreviewItemPayload,
)
from lncrawler_api.routers.novels import _ViewerRequest
from lncrawler_api.serializers.novels_serializers import (
    NovelSerializer,
    SimilarNovelSerializer,
)
from lncrawler_api.serializers.reading_lists_serializers import (
    ReadingListCollaboratorSerializer,
    ReadingListItemSerializer,
    ReadingListPreviewItemSerializer,
    ReadingListSerializer,
)
from lncrawler_api.serializers.users_serializers import (
    ReadingHistoryListItemSerializer,
)
from lncrawler_api.services.reading_history import history_queryset
from lncrawler_api.tests.helpers import (
    _canon,
    bare_novel,
    make_novel,
    make_source,
    set_adult,
)
from lncrawler_api.utils.query_helpers import novel_queryset, reading_lists_queryset

ANON_IP = "203.0.113.7"


def _drf(serializer: Any, obj: Any, many: bool = False, **kwargs: Any) -> Any:
    """The DRF oracle's ``.data`` for ``obj`` (or for a list of them)."""
    return serializer(obj, many=many, **kwargs).data


def _payload(
    payload: type[ProfiledPayload[Any]], obj: Any, many: bool = False, **kwargs: Any
) -> Any:
    """The payload's output for ``obj`` (or for an iterable of them)."""
    instance = payload(**kwargs)
    return instance.build_many(obj) if many else instance.build(obj)


def _counted(run: Callable[[], Any]) -> tuple[Any, int]:
    with CaptureQueriesContext(connection) as captured:
        result = run()
    return result, len(captured.captured_queries)


def _assert_pair(
    test: TestCase, label: str, drf: Callable[[], Any], payload: Callable[[], Any]
) -> None:
    # The similar-novel fallback is cached: each side starts from a cold cache, as a first request does.
    cache.clear()
    expected, expected_queries = _counted(drf)
    cache.clear()
    actual, actual_queries = _counted(payload)
    test.assertEqual(_canon(actual), _canon(expected), label)
    test.assertEqual(actual_queries, expected_queries, f"{label}: query count")


def _contexts(viewer: CustomUser | None) -> dict[str, dict[str, Any]]:
    """The request shapes the routers pass: none, an anonymous request, a session user and a token
    user swapped in with ``_ViewerRequest`` (Ninja leaves ``request.user`` anonymous for tokens)."""
    user = viewer if viewer is not None else AnonymousUser()
    anonymous = RequestFactory().get("/", REMOTE_ADDR=ANON_IP)
    anonymous.user = AnonymousUser()
    session = RequestFactory().get("/", REMOTE_ADDR=ANON_IP)
    session.user = user
    token = RequestFactory().get("/", REMOTE_ADDR=ANON_IP)
    return {
        "none": {},
        "anonymous": {"request": anonymous},
        "session": {"request": session},
        "swapped_user": {"request": _ViewerRequest(token, user)},
    }


def _with_library_bookmark(novel: Novel, owner: CustomUser | None) -> Novel:
    """What the library view attaches to a library item: the owner's bookmark and star rating."""
    if owner is None:
        return novel
    bookmark = (
        NovelBookmark.objects.select_related("folder")
        .filter(user=owner, novel=novel)
        .first()
    )
    if bookmark is not None:
        cast(Any, bookmark).owner_rating = (
            NovelRating.objects.filter(user=owner, novel=novel)
            .values_list("rating", flat=True)
            .first()
        )
        cast(Any, novel).library_bookmark = bookmark
    return novel


class _NovelFixtures(TestCase):
    """Four novels with different shapes, users with a library and lists, and a reader's history."""

    def setUp(self) -> None:
        self.alice = CustomUser.objects.create_user(
            username="alice", email="alice@example.test", password="pw"
        )
        self.alice.profile_pic = "profile_pics/alice.png"
        self.alice.save()
        self.bob = CustomUser.objects.create_user(
            username="bob", email="bob@example.test", password="pw"
        )
        self.reader = CustomUser.objects.create_user(
            username="reader", email="reader@example.test", password="pw"
        )

        # Alpha: two sources, one on a dead site with a non-ASCII title; both have cover files.
        self.alpha = make_novel("Alpha Ünï ✨", "alpha")
        self.alpha_src = NovelFromSource.objects.get(novel=self.alpha)
        NovelFromSource.objects.filter(pk=self.alpha_src.pk).update(
            source_folder="alpha-src",
            cover_file="cover.jpg",
            cover_min_file="cover_min.jpg",
            overview_picture_file="overview.jpg",
            total_views=107,
            upvotes=7,
            downvotes=2,
            chapters_count=4,
            available_chapters_count=3,
        )
        self.french = make_source(
            self.alpha,
            language="fr",
            external=ExternalSource.objects.create(
                source_name="fr-dead", status="dead"
            ),
            title="Dé ✨",
            source_url="http://alpha/fr",
        )
        NovelFromSource.objects.filter(pk=self.french.pk).update(
            source_folder="alpha-fr",
            cover_file="cover.jpg",
            cover_min_file="cover_min.jpg",
            overview_picture_file="overview.jpg",
            total_views=7,
        )
        WeeklySourceView.objects.create(
            source=self.alpha_src, day=timezone.localdate(), views=3
        )
        chapter = Chapter.objects.create(
            novel_from_source=self.alpha_src,
            chapter_id=1,
            url="http://alpha/1",
            title="Un œuf ✨",
            has_content=True,
        )
        ReadingHistory.objects.create(
            user=self.reader,
            novel=self.alpha,
            source=self.alpha_src,
            current_chapter=chapter,
            position=0.4,
        )

        # Beta: one source with no cover files (null images); alice's history on it has no chapter yet.
        self.beta = make_novel("Beta", "beta")
        self.beta_src = NovelFromSource.objects.get(novel=self.beta)
        ReadingHistory.objects.create(
            user=self.alice, novel=self.beta, source=self.beta_src, current_chapter=None
        )

        ReadingHistory.objects.create(
            user=self.reader,
            novel=self.beta,
            source=self.beta_src,
            current_chapter=None,
        )

        # Gamma: no sources at all, so no canonical source and no suggested source.
        self.gamma = bare_novel("gamma")

        # Delta: adult, so the lists drop it for viewers who may not see it.
        self.delta = make_novel("Delta", "delta")
        set_adult(NovelFromSource.objects.get(novel=self.delta))

        # Ratings: alice rates alpha, an anonymous visitor (by IP) rates it too; beta has none.
        NovelRating.objects.create(novel=self.alpha, user=self.alice, rating=4)
        NovelRating.objects.create(novel=self.alpha, ip_address=ANON_IP, rating=2)

        # Library: alice's bookmark on alpha has a folder and a note; bob bookmarks alpha without one.
        folder = LibraryFolder.objects.create(user=self.alice, name="Lecture ✨")
        NovelBookmark.objects.create(
            user=self.alice, novel=self.alpha, folder=folder, note="Très bien"
        )
        NovelBookmark.objects.create(user=self.alice, novel=self.beta, note=None)
        NovelBookmark.objects.create(user=self.bob, novel=self.alpha)

        NovelSimilarity.objects.create(
            from_novel=self.alpha, to_novel=self.beta, similarity=0.8
        )
        NovelSimilarity.objects.create(
            from_novel=self.alpha, to_novel=self.delta, similarity=0.5
        )

        # Reading lists: alice's public list (with an adult item), her private list shared with bob as an
        # editor, an empty public list, and bob's private list that alice cannot see.
        self.public = ReadingList.objects.create(
            title="Picks ✨", description="Déjà lu", user=self.alice, is_public=True
        )
        ReadingListItem.objects.create(
            reading_list=self.public, novel=self.alpha, note="ok", position=1
        )
        ReadingListItem.objects.create(
            reading_list=self.public, novel=self.beta, note=None, position=2
        )
        ReadingListItem.objects.create(
            reading_list=self.public, novel=self.delta, position=3
        )
        self.private = ReadingList.objects.create(
            title="Privée", description=None, user=self.alice, is_public=False
        )
        ReadingListItem.objects.create(
            reading_list=self.private, novel=self.alpha, position=1
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.private,
            user=self.bob,
            role=ReadingListCollaborator.EDITOR,
        )
        self.empty = ReadingList.objects.create(
            title="Vide", user=self.alice, is_public=True
        )
        self.bob_private = ReadingList.objects.create(
            title="Secret de Bob", user=self.bob, is_public=False
        )
        ReadingListItem.objects.create(
            reading_list=self.bob_private, novel=self.beta, position=1
        )

    def viewers(self) -> list[CustomUser | None]:
        return [self.alice, self.bob, None]

    def novel(
        self,
        pk: Any,
        profile: str,
        viewer: CustomUser | None,
        languages: list[str] | None,
    ) -> Novel:
        """The novel as the router fetches it for ``profile``: annotated and prefetched."""
        return novel_queryset(
            Novel.objects.filter(pk=pk),
            user=viewer,
            profile=profile,
            ip=ANON_IP,
            languages=languages,
        ).get()

    def reading_list(self, pk: Any, viewer: CustomUser | None) -> ReadingList:
        return reading_lists_queryset(user=viewer, full=True).get(pk=pk)

    def lists_queryset(self, viewer: CustomUser | None) -> QuerySet[ReadingList]:
        return reading_lists_queryset(user=viewer, full=False).order_by("pk")


class NovelPayloadParityTests(_NovelFixtures):
    def test_card_library_and_preview_match_over_every_viewer_and_language_scope(
        self,
    ) -> None:
        for viewer in self.viewers():
            for context_name, context in _contexts(viewer).items():
                for languages in (None, ["fr"]):
                    scoped: dict[str, Any] = dict(context)
                    if languages:
                        scoped["languages"] = languages
                    for profile in ("card", "library", "preview"):
                        for novel in (self.alpha, self.beta, self.gamma, self.delta):
                            label = f"{novel.slug}/{profile}/{viewer}/{context_name}/{languages}"
                            drf_novel = self.novel(novel.pk, profile, viewer, languages)
                            payload_novel = self.novel(
                                novel.pk, profile, viewer, languages
                            )
                            if profile == "library":
                                drf_novel = _with_library_bookmark(drf_novel, viewer)
                                payload_novel = _with_library_bookmark(
                                    payload_novel, viewer
                                )
                            _assert_pair(
                                self,
                                label,
                                partial(
                                    _drf,
                                    NovelSerializer,
                                    drf_novel,
                                    profile=profile,
                                    context=scoped,
                                ),
                                partial(
                                    _payload,
                                    NovelPayload,
                                    payload_novel,
                                    profile=profile,
                                    context=scoped,
                                ),
                            )

    def test_bare_novel_matches_the_profiles_that_read_no_counters(self) -> None:
        """Without the card annotations only the profiles that read none of them build; the others fail
        loudly on both sides (the serializer and the payload).

        Un-annotated alpha detail is skipped: both DRF and the payload raise AttributeError there, but detail
        lists the sources before it reads the first counter, and each source's ``external_source`` lazy-loads,
        which queryguard fails as an N+1 first. Production always annotates (``novel_queryset``), so the only
        checked detail case is the source-less gamma."""
        context: dict[str, Any] = {"request": None}
        for profile in NovelPayload.profiles:
            novels = (self.gamma,) if profile == "detail" else (self.alpha, self.gamma)
            for novel in novels:
                label = f"bare/{novel.slug}/{profile}"
                drf_novel = Novel.objects.get(pk=novel.pk)
                payload_novel = Novel.objects.get(pk=novel.pk)
                if profile in ("card", "detail"):
                    with self.assertRaisesMessage(AttributeError, "card_"):
                        _drf(
                            NovelSerializer, drf_novel, profile=profile, context=context
                        )
                    with self.assertRaisesMessage(AttributeError, "card_"):
                        _payload(
                            NovelPayload,
                            payload_novel,
                            profile=profile,
                            context=context,
                        )
                    continue
                _assert_pair(
                    self,
                    label,
                    partial(
                        _drf,
                        NovelSerializer,
                        drf_novel,
                        profile=profile,
                        context=context,
                    ),
                    partial(
                        _payload,
                        NovelPayload,
                        payload_novel,
                        profile=profile,
                        context=context,
                    ),
                )

    def _check_detail(
        self,
        viewer: CustomUser | None,
        context: dict[str, Any],
        languages: list[str] | None,
        novel: Novel,
    ) -> None:
        """One detail build per side. Each detail case is its own test: queryguard flags the similar-novel
        prefetch when one test repeats it, so a test builds the detail profile once."""
        scoped = dict(context)
        if languages:
            scoped["languages"] = languages
        drf_novel = self.novel(novel.pk, "detail", viewer, languages)
        payload_novel = self.novel(novel.pk, "detail", viewer, languages)
        _assert_pair(
            self,
            f"detail/{novel.slug}/{viewer}/{sorted(context)}/{languages}",
            partial(_drf, NovelSerializer, drf_novel, profile="detail", context=scoped),
            partial(
                _payload, NovelPayload, payload_novel, profile="detail", context=scoped
            ),
        )

    def test_detail_alice_no_request(self) -> None:
        self._check_detail(self.alice, _contexts(self.alice)["none"], None, self.alpha)

    def test_detail_alice_anonymous_request(self) -> None:
        self._check_detail(
            self.alice, _contexts(self.alice)["anonymous"], None, self.alpha
        )

    def test_detail_alice_session(self) -> None:
        self._check_detail(
            self.alice, _contexts(self.alice)["session"], None, self.alpha
        )

    def test_detail_alice_token_swapped_user(self) -> None:
        self._check_detail(
            self.alice, _contexts(self.alice)["swapped_user"], None, self.alpha
        )

    def test_detail_bob_session_bookmark_without_folder(self) -> None:
        self._check_detail(self.bob, _contexts(self.bob)["session"], None, self.alpha)

    def test_detail_bob_token_swapped_user(self) -> None:
        self._check_detail(
            self.bob, _contexts(self.bob)["swapped_user"], None, self.alpha
        )

    def test_detail_anonymous_rated_by_ip(self) -> None:
        self._check_detail(None, _contexts(None)["anonymous"], None, self.alpha)

    def test_detail_language_scope_french(self) -> None:
        self._check_detail(
            self.alice, _contexts(self.alice)["session"], ["fr"], self.alpha
        )

    def test_detail_novel_without_sources(self) -> None:
        self._check_detail(
            self.alice, _contexts(self.alice)["session"], None, self.gamma
        )

    def test_detail_without_prefetched_history_matches_the_serializer(self) -> None:
        """The viewer's progress is not prefetched (``user=None``), so the payload looks it up itself and
        memoises it for ``get_reading_history`` and ``get_reading_source``. Alice's history is on beta."""
        context = _contexts(self.alice)["session"]

        def unprefetched() -> Novel:
            return novel_queryset(
                Novel.objects.filter(pk=self.beta.pk),
                user=None,
                profile="detail",
                ip=ANON_IP,
            ).get()

        drf_novel = unprefetched()
        payload_novel = unprefetched()
        _assert_pair(
            self,
            "detail/beta/unprefetched-history",
            partial(
                _drf, NovelSerializer, drf_novel, profile="detail", context=context
            ),
            partial(
                _payload, NovelPayload, payload_novel, profile="detail", context=context
            ),
        )

    def test_similar_novel_detail_matches_the_serializer(self) -> None:
        """The similarity-carrying card, in the one profile whose similar-novel list it builds."""
        scoped = {**_contexts(self.alice)["session"], "similarity": 0.8}
        drf_novel = self.novel(self.beta.pk, "detail", self.alice, None)
        payload_novel = self.novel(self.beta.pk, "detail", self.alice, None)
        _assert_pair(
            self,
            "similar/detail",
            partial(
                _drf,
                SimilarNovelSerializer,
                drf_novel,
                profile="detail",
                context=scoped,
            ),
            partial(
                _payload,
                SimilarNovelPayload,
                payload_novel,
                profile="detail",
                context=scoped,
            ),
        )

    def test_similar_novel_cards_match_the_serializer(self) -> None:
        for profile in ("card", "library", "preview"):
            for context_name, context in _contexts(self.alice).items():
                scoped = {**context, "similarity": 0.8}
                drf_novel = self.novel(self.beta.pk, profile, self.alice, None)
                payload_novel = self.novel(self.beta.pk, profile, self.alice, None)
                _assert_pair(
                    self,
                    f"similar/{profile}/{context_name}",
                    partial(
                        _drf,
                        SimilarNovelSerializer,
                        drf_novel,
                        profile=profile,
                        context=scoped,
                    ),
                    partial(
                        _payload,
                        SimilarNovelPayload,
                        payload_novel,
                        profile=profile,
                        context=scoped,
                    ),
                )

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            NovelPayload(profile="nope")
        with self.assertRaises(ValueError):
            SimilarNovelPayload(profile="nope")


class NovelBuildManyParityTests(_NovelFixtures):
    """``build_many`` is what the routers call (novel cards, the pinned novels of ``/me``), so each profile is
    compared as one many-novel page against the serializer's ``many=True`` output."""

    def _page(
        self,
        profile: str,
        viewer: CustomUser | None,
        languages: list[str] | None,
    ) -> list[Novel]:
        """The fixture novels as one router page, annotated and prefetched. Library items get the bookmark and
        the ``user_bookmarks`` flag that ``services/library.py`` sets."""
        novels = list(
            novel_queryset(
                Novel.objects.order_by("pk"),
                user=viewer,
                profile=profile,
                ip=ANON_IP,
                languages=languages,
            )
        )
        if profile == "library":
            for novel in novels:
                _with_library_bookmark(novel, viewer)
                cast(Any, novel).user_bookmarks = (
                    [True] if getattr(novel, "library_bookmark", None) else []
                )
        return novels

    def _assert_many(
        self,
        profile: str,
        viewer: CustomUser | None,
        context_name: str,
        languages: list[str] | None,
    ) -> None:
        context = dict(_contexts(viewer)[context_name])
        if languages:
            context["languages"] = languages
        _assert_pair(
            self,
            f"many/{profile}/{viewer}/{context_name}/{languages}",
            partial(
                _drf,
                NovelSerializer,
                self._page(profile, viewer, languages),
                many=True,
                profile=profile,
                context=context,
            ),
            partial(
                _payload,
                NovelPayload,
                self._page(profile, viewer, languages),
                many=True,
                profile=profile,
                context=context,
            ),
        )

    def _assert_profile_over_every_viewer(self, profile: str) -> None:
        for viewer in self.viewers():
            for context_name in ("anonymous", "session", "swapped_user"):
                for languages in (None, ["fr"]):
                    self._assert_many(profile, viewer, context_name, languages)

    def test_many_cards_match_the_serializer(self) -> None:
        self._assert_profile_over_every_viewer("card")

    def test_many_previews_match_the_serializer(self) -> None:
        self._assert_profile_over_every_viewer("preview")

    def test_many_library_items_match_the_serializer(self) -> None:
        self._assert_profile_over_every_viewer("library")


class ReadingHistoryListItemParityTests(_NovelFixtures):
    def test_rows_and_list_match_the_serializer(self) -> None:
        for context_name, context in _contexts(self.reader).items():
            drf_rows = list(history_queryset(self.reader))
            payload_rows = list(history_queryset(self.reader))
            self.assertEqual(len(drf_rows), 2, context_name)
            for index, (drf_row, payload_row) in enumerate(
                zip(drf_rows, payload_rows, strict=True)
            ):
                _assert_pair(
                    self,
                    f"history/{context_name}/row{index}",
                    partial(
                        _drf, ReadingHistoryListItemSerializer, drf_row, context=context
                    ),
                    partial(
                        _payload,
                        ReadingHistoryListItemPayload,
                        payload_row,
                        context=context,
                    ),
                )
            _assert_pair(
                self,
                f"history/{context_name}/many",
                partial(
                    _drf,
                    ReadingHistoryListItemSerializer,
                    history_queryset(self.reader),
                    many=True,
                    context=context,
                ),
                partial(
                    _payload,
                    ReadingHistoryListItemPayload,
                    history_queryset(self.reader),
                    many=True,
                    context=context,
                ),
            )


class ReadingListParityTests(_NovelFixtures):
    def test_every_profile_matches_the_serializer_for_every_list_and_viewer(
        self,
    ) -> None:
        lists = {
            "public": self.public,
            "private": self.private,
            "empty": self.empty,
            "secret": self.bob_private,
        }
        for viewer in self.viewers():
            for context_name, context in _contexts(viewer).items():
                for list_name, reading_list in lists.items():
                    for profile in ReadingListPayload.profiles:
                        drf_list = self.reading_list(reading_list.pk, viewer)
                        payload_list = self.reading_list(reading_list.pk, viewer)
                        _assert_pair(
                            self,
                            f"{list_name}/{profile}/{viewer}/{context_name}",
                            partial(
                                _drf,
                                ReadingListSerializer,
                                drf_list,
                                profile=profile,
                                context=context,
                            ),
                            partial(
                                _payload,
                                ReadingListPayload,
                                payload_list,
                                profile=profile,
                                context=context,
                            ),
                        )

    def test_many_lists_match_the_serializer(self) -> None:
        for viewer in self.viewers():
            context = _contexts(viewer)["session"]
            _assert_pair(
                self,
                f"many/{viewer}",
                partial(
                    _drf,
                    ReadingListSerializer,
                    self.lists_queryset(viewer),
                    many=True,
                    context=context,
                ),
                partial(
                    _payload,
                    ReadingListPayload,
                    self.lists_queryset(viewer),
                    many=True,
                    context=context,
                ),
            )

    def test_items_preview_and_collaborators_match_the_serializers(self) -> None:
        for viewer in self.viewers():
            for context_name, context in _contexts(viewer).items():
                label = f"{viewer}/{context_name}"
                drf_items = list(
                    cast(Any, self.reading_list(self.public.pk, viewer)).visible_items
                )
                payload_items = list(
                    cast(Any, self.reading_list(self.public.pk, viewer)).visible_items
                )
                _assert_pair(
                    self,
                    f"items/{label}",
                    partial(
                        _drf,
                        ReadingListItemSerializer,
                        drf_items,
                        many=True,
                        context=context,
                    ),
                    partial(
                        _payload,
                        ReadingListItemPayload,
                        payload_items,
                        many=True,
                        context=context,
                    ),
                )
                drf_first = cast(
                    Any, self.reading_list(self.public.pk, viewer)
                ).visible_items[0]
                payload_first = cast(
                    Any, self.reading_list(self.public.pk, viewer)
                ).visible_items[0]
                _assert_pair(
                    self,
                    f"preview/{label}",
                    partial(
                        _drf,
                        ReadingListPreviewItemSerializer,
                        drf_first,
                        context=context,
                    ),
                    partial(
                        _payload,
                        ReadingListPreviewItemPayload,
                        payload_first,
                        context=context,
                    ),
                )
                drf_rows = ReadingListCollaborator.objects.filter(
                    reading_list=self.private
                ).order_by("pk")
                payload_rows = ReadingListCollaborator.objects.filter(
                    reading_list=self.private
                ).order_by("pk")
                _assert_pair(
                    self,
                    f"collaborators/{label}",
                    partial(
                        _drf,
                        ReadingListCollaboratorSerializer,
                        drf_rows,
                        many=True,
                        context=context,
                    ),
                    partial(
                        _payload,
                        ReadingListCollaboratorPayload,
                        payload_rows,
                        many=True,
                        context=context,
                    ),
                )

    def test_null_description_empty_list_and_collaborator_role(self) -> None:
        bob_view = _contexts(self.bob)["session"]
        detail = ReadingListPayload(profile="detail", context=bob_view).build(
            self.reading_list(self.private.pk, self.bob)
        )
        self.assertIsNone(detail["description"])
        self.assertEqual(detail["user_role"], "editor")
        alice_view = _contexts(self.alice)["session"]
        empty = ReadingListPayload(profile="card", context=alice_view).build(
            self.reading_list(self.empty.pk, self.alice)
        )
        self.assertEqual(empty["items_count"], 0)
        self.assertIsNone(empty["first_item"])
        self.assertEqual(empty["items_ids"], [])

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ReadingListPayload(profile="nope")
