"""Payloads must render what the DRF serializers rendered, and run the same queries.

The DRF ``UserSerializer`` (compact) and ``ReviewSerializer`` / ``ReactionSerializer``
are the oracles. Each ported profile is compared over fixtures that cover nulls (no
canonical source, no profile picture), anonymous and token viewers, and the
prefetched and bare querysets. ``_canon`` compares key order, values and the exact
Python type of every leaf; DRF's ``ReturnDict``/``ReturnList`` are compared as
``dict``/``list`` because they are only subclasses of those.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.db.models import QuerySet
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from auth_app.models import CustomUser
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.payloads.reviews import ReactionPayload, ReviewPayload
from lncrawler_api.payloads.users import UserPayload
from lncrawler_api.routers.novels import _ViewerRequest
from lncrawler_api.serializers.reviews_serializers import (
    ReactionSerializer,
    ReviewSerializer,
)
from lncrawler_api.serializers.users_serializers import UserSerializer
from lncrawler_api.services.reviews import list_reviews_queryset
from lncrawler_api.tests.helpers import _canon, bare_novel, make_novel

# Distinct on purpose: a swapped created_at / updated_at must change the output.
REVIEW_CREATED = datetime(2026, 3, 4, 10, 0, tzinfo=UTC)
REVIEW_UPDATED = datetime(2026, 3, 9, 18, 30, tzinfo=UTC)


def _run(build: Callable[..., Any], *args: Any) -> tuple[Any, int]:
    """The output of ``build(*args)`` and the number of queries it ran."""
    with CaptureQueriesContext(connection) as captured:
        out = build(*args)
    return out, len(captured.captured_queries)


class PayloadParityBase(TestCase):
    def setUp(self) -> None:
        self.alice = CustomUser.objects.create_user(
            username="alice", email="alice@example.test", password="pw"
        )
        self.alice.profile_pic = "profile_pics/alice.png"
        self.alice.save()
        self.bob = CustomUser.objects.create_user(
            username="bob", email="bob@example.test", password="pw"
        )
        self.novel = make_novel("Alpha", "alpha")
        self.bare = bare_novel("bare")  # no source: canonical source is null
        self.review = Review.objects.create(
            novel=self.novel,
            user=self.alice,
            title="Très bien",
            content="Déjà lu, « à relire » ✨",
            rating=4,
        )
        # auto_now fields are set on save, so they are overwritten with update().
        Review.objects.filter(pk=self.review.pk).update(
            created_at=REVIEW_CREATED, updated_at=REVIEW_UPDATED
        )
        self.bare_review = Review.objects.create(
            novel=self.bare, user=self.bob, title="Meh", content="Skip", rating=2
        )
        heart = ReviewReaction.objects.create(
            review=self.review,
            user=self.bob,
            ip_address="198.51.100.2",
            reaction="heart",
        )
        sparkle = ReviewReaction.objects.create(
            review=self.review,
            user=None,
            ip_address="203.0.113.7",
            reaction="sparkle",
        )
        ReviewReaction.objects.filter(pk=heart.pk).update(
            created_at=datetime(2026, 3, 5, 8, 15, tzinfo=UTC)
        )
        ReviewReaction.objects.filter(pk=sparkle.pk).update(
            created_at=datetime(2026, 3, 6, 21, 45, tzinfo=UTC)
        )

    def contexts(self) -> dict[str, dict[str, Any]]:
        """The request shapes the routers pass: none, anonymous, token viewers.

        Ninja leaves ``request.user`` anonymous for token auth, so the viewer is
        carried by ``_ViewerRequest`` exactly as in production.
        """
        factory = RequestFactory()
        anonymous = factory.get("/", REMOTE_ADDR="203.0.113.7")
        token_alice = factory.get("/", REMOTE_ADDR="198.51.100.9")
        token_bob = factory.get("/", REMOTE_ADDR="198.51.100.2")
        return {
            "no_request": {},
            "anonymous": {"request": _ViewerRequest(anonymous, AnonymousUser())},
            "token_alice": {"request": _ViewerRequest(token_alice, self.alice)},
            "token_bob": {"request": _ViewerRequest(token_bob, self.bob)},
        }

    def assertSameOutput(self, drf: Any, payload: Any, label: str) -> None:
        self.assertEqual(_canon(payload), _canon(drf), label)

    def review_queryset(self, slug: str, prefetched: bool) -> QuerySet[Review]:
        if prefetched:
            return list_reviews_queryset(slug)
        return Review.objects.filter(novel__slug=slug)


def _drf_user(user_pk: int, context: dict[str, Any]) -> Any:
    return UserSerializer(
        CustomUser.objects.get(pk=user_pk), profile="compact", context=context
    ).data


def _payload_user(user_pk: int, context: dict[str, Any]) -> Any:
    return UserPayload(profile="compact", context=context).build(
        CustomUser.objects.get(pk=user_pk)
    )


def _drf_users_many(context: dict[str, Any]) -> Any:
    return UserSerializer(
        CustomUser.objects.order_by("pk"),
        many=True,
        profile="compact",
        context=context,
    ).data


def _payload_users_many(context: dict[str, Any]) -> Any:
    return UserPayload(profile="compact", context=context).build_many(
        CustomUser.objects.order_by("pk")
    )


def _drf_reviews_many(
    queryset: QuerySet[Review], profile: str, context: dict[str, Any]
) -> Any:
    return ReviewSerializer(queryset, many=True, profile=profile, context=context).data


def _payload_reviews_many(
    queryset: QuerySet[Review], profile: str, context: dict[str, Any]
) -> Any:
    return ReviewPayload(profile=profile, context=context).build_many(queryset)


def _drf_review_one(
    review_pk: UUID, slug: str, profile: str, context: dict[str, Any]
) -> Any:
    review = list_reviews_queryset(slug).get(pk=review_pk)
    return ReviewSerializer(review, profile=profile, context=context).data


def _payload_review_one(
    review_pk: UUID, slug: str, profile: str, context: dict[str, Any]
) -> Any:
    review = list_reviews_queryset(slug).get(pk=review_pk)
    return ReviewPayload(profile=profile, context=context).build(review)


class UserPayloadParityTests(PayloadParityBase):
    def test_compact_matches_drf_with_and_without_picture(self) -> None:
        for name, context in self.contexts().items():
            for user in (self.alice, self.bob):
                label = f"{name}/{user.username}"
                drf, drf_queries = _run(_drf_user, user.pk, context)
                ours, our_queries = _run(_payload_user, user.pk, context)
                self.assertSameOutput(drf, ours, label)
                self.assertEqual(our_queries, drf_queries, label)

    def test_list_matches_drf_many(self) -> None:
        context = self.contexts()["token_alice"]
        drf, drf_queries = _run(_drf_users_many, context)
        ours, our_queries = _run(_payload_users_many, context)
        self.assertSameOutput(drf, ours, "many")
        self.assertEqual(our_queries, drf_queries, "many")

    def test_unknown_profile_raises_like_drf(self) -> None:
        with self.assertRaises(ValueError):
            UserSerializer(profile="nope")
        with self.assertRaises(ValueError):
            UserPayload(profile="me")


class ReviewPayloadParityTests(PayloadParityBase):
    def test_many_matches_drf_for_every_profile_context_and_queryset(self) -> None:
        for profile in ReviewPayload.profiles:
            for prefetched in (True, False):
                for name, context in self.contexts().items():
                    label = f"{profile}/prefetched={prefetched}/{name}"
                    queryset = self.review_queryset(self.novel.slug, prefetched)
                    drf, drf_queries = _run(
                        _drf_reviews_many, queryset, profile, context
                    )
                    queryset = self.review_queryset(self.novel.slug, prefetched)
                    ours, our_queries = _run(
                        _payload_reviews_many, queryset, profile, context
                    )
                    self.assertSameOutput(drf, ours, label)
                    self.assertEqual(our_queries, drf_queries, label)

    def test_single_matches_drf_including_null_canonical_source(self) -> None:
        for profile in ReviewPayload.profiles:
            for review in (self.review, self.bare_review):
                for name, context in self.contexts().items():
                    label = f"{profile}/{review.novel.slug}/{name}"
                    args = (review.pk, review.novel.slug, profile, context)
                    drf, drf_queries = _run(_drf_review_one, *args)
                    ours, our_queries = _run(_payload_review_one, *args)
                    self.assertSameOutput(drf, ours, label)
                    self.assertEqual(our_queries, drf_queries, label)

    def test_null_canonical_title_and_null_picture_in_detail(self) -> None:
        context = self.contexts()["no_request"]
        ours = ReviewPayload(profile="detail", context=context).build(
            list_reviews_queryset(self.bare.slug).get(pk=self.bare_review.pk)
        )
        self.assertIsNone(ours["novel_title"])
        self.assertIsNone(ours["user"]["profile_pic"])
        self.assertEqual(ours["reactions"], [])
        self.assertIsNone(ours["current_user_reaction"])

    def test_unknown_profile_raises_like_drf(self) -> None:
        with self.assertRaises(ValueError):
            ReviewSerializer(profile="nope")
        with self.assertRaises(ValueError):
            ReviewPayload(profile="nope")


class ReactionPayloadParityTests(PayloadParityBase):
    def test_reaction_matches_drf(self) -> None:
        for reaction in ReviewReaction.objects.order_by("pk"):
            drf = ReactionSerializer(reaction).data
            ours = ReactionPayload().build(reaction)
            self.assertSameOutput(drf, ours, str(reaction.pk))
