"""Snapshots of the user, review and reaction payloads, over the fixtures and viewers the routers use.

``SHAPES`` pins, per payload class and profile, the key order, leaf types and nulls seen across the
scenarios (``helpers.matches_shape`` reads them). ``ITEMS`` pins the length of every list scenario and
``QUERIES`` the query count of every scenario. The fixtures cover nulls (no canonical source, no profile picture), anonymous and token
viewers, and the prefetched and bare querysets.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase

from auth_app.models import CustomUser
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.payloads.reviews import ReactionPayload, ReviewPayload
from lncrawler_api.payloads.users import UserPayload
from lncrawler_api.routers.novels import _ViewerRequest
from lncrawler_api.services.reviews import list_reviews_queryset
from lncrawler_api.tests.helpers import (
    Scenario,
    assert_snapshot,
    bare_novel,
    make_novel,
    measure,
    nullable,
)

# @@SNAPSHOTS@@
SHAPES: dict[str, Any] = {
    "ReactionPayload.default": (
        ("id", "str"),
        ("reaction", "str"),
    ),
    "ReviewPayload.card": (
        ("id", "str"),
        ("novel_title", "str?"),
        ("novel_slug", "str"),
        (
            "user",
            (
                ("id", "int"),
                ("username", "str"),
                ("profile_pic", "str?"),
            ),
        ),
        ("title", "str"),
        ("content", "str"),
        ("rating", "int"),
        ("created_at", "str"),
    ),
    "ReviewPayload.detail": (
        ("id", "str"),
        ("novel_title", "str?"),
        ("novel_slug", "str"),
        (
            "user",
            (
                ("id", "int"),
                ("username", "str"),
                ("profile_pic", "str?"),
            ),
        ),
        ("title", "str"),
        ("content", "str"),
        ("rating", "int"),
        ("created_at", "str"),
        ("updated_at", "str"),
        ("reaction_count", "int"),
        (
            "reactions",
            (
                (
                    ("id", "str"),
                    ("reaction", "str"),
                ),
            ),
        ),
        (
            "current_user_reaction",
            nullable(
                (
                    ("id", "str"),
                    ("reaction", "str"),
                )
            ),
        ),
    ),
    "UserPayload.compact": (
        ("id", "int"),
        ("username", "str"),
        ("profile_pic", "str?"),
    ),
}
ITEMS: dict[str, int] = {
    "reviews/card/prefetched=False/anonymous": 1,
    "reviews/card/prefetched=False/no_request": 1,
    "reviews/card/prefetched=False/token_alice": 1,
    "reviews/card/prefetched=False/token_bob": 1,
    "reviews/card/prefetched=True/anonymous": 1,
    "reviews/card/prefetched=True/no_request": 1,
    "reviews/card/prefetched=True/token_alice": 1,
    "reviews/card/prefetched=True/token_bob": 1,
    "reviews/detail/prefetched=False/anonymous": 1,
    "reviews/detail/prefetched=False/no_request": 1,
    "reviews/detail/prefetched=False/token_alice": 1,
    "reviews/detail/prefetched=False/token_bob": 1,
    "reviews/detail/prefetched=True/anonymous": 1,
    "reviews/detail/prefetched=True/no_request": 1,
    "reviews/detail/prefetched=True/token_alice": 1,
    "reviews/detail/prefetched=True/token_bob": 1,
    "users-many": 2,
}

QUERIES: dict[str, int] = {
    "reaction/1": 0,
    "reaction/2": 0,
    "review/card/alpha/anonymous": 3,
    "review/card/alpha/no_request": 3,
    "review/card/alpha/token_alice": 3,
    "review/card/alpha/token_bob": 3,
    "review/card/bare/anonymous": 2,
    "review/card/bare/no_request": 2,
    "review/card/bare/token_alice": 2,
    "review/card/bare/token_bob": 2,
    "review/detail/alpha/anonymous": 3,
    "review/detail/alpha/no_request": 3,
    "review/detail/alpha/token_alice": 3,
    "review/detail/alpha/token_bob": 3,
    "review/detail/bare/anonymous": 2,
    "review/detail/bare/no_request": 2,
    "review/detail/bare/token_alice": 2,
    "review/detail/bare/token_bob": 2,
    "reviews/card/prefetched=False/anonymous": 4,
    "reviews/card/prefetched=False/no_request": 4,
    "reviews/card/prefetched=False/token_alice": 4,
    "reviews/card/prefetched=False/token_bob": 4,
    "reviews/card/prefetched=True/anonymous": 4,
    "reviews/card/prefetched=True/no_request": 4,
    "reviews/card/prefetched=True/token_alice": 4,
    "reviews/card/prefetched=True/token_bob": 4,
    "reviews/detail/prefetched=False/anonymous": 7,
    "reviews/detail/prefetched=False/no_request": 6,
    "reviews/detail/prefetched=False/token_alice": 7,
    "reviews/detail/prefetched=False/token_bob": 7,
    "reviews/detail/prefetched=True/anonymous": 4,
    "reviews/detail/prefetched=True/no_request": 4,
    "reviews/detail/prefetched=True/token_alice": 4,
    "reviews/detail/prefetched=True/token_bob": 4,
    "user/anonymous/alice": 1,
    "user/anonymous/bob": 1,
    "user/no_request/alice": 1,
    "user/no_request/bob": 1,
    "user/token_alice/alice": 1,
    "user/token_alice/bob": 1,
    "user/token_bob/alice": 1,
    "user/token_bob/bob": 1,
    "users-many": 1,
}

# Distinct on purpose: a swapped created_at / updated_at must change the output.
REVIEW_CREATED = datetime(2026, 3, 4, 10, 0, tzinfo=UTC)
REVIEW_UPDATED = datetime(2026, 3, 9, 18, 30, tzinfo=UTC)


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

    def review_queryset(self, slug: str, prefetched: bool) -> Any:
        if prefetched:
            return list_reviews_queryset(slug)
        return Review.objects.filter(novel__slug=slug)


def _build(payload: type[Any], obj: Any, *, many: bool = False, **kwargs: Any) -> Any:
    """The payload's output for ``obj`` (or for an iterable of them), built with a fresh instance."""
    instance = payload(**kwargs)
    return instance.build_many(obj) if many else instance.build(obj)


def _fetch_build(
    fetch: Callable[[], Any], payload: type[Any], *, many: bool = False, **kwargs: Any
) -> Any:
    """Fetch the object(s), then build them: the fetch is measured too, as in the routers."""
    return _build(payload, fetch(), many=many, **kwargs)


def _user_scenarios(test: PayloadParityBase) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for name, context in test.contexts().items():
        for user in (test.alice, test.bob):
            scenarios.append(
                (
                    f"user/{name}/{user.username}",
                    "UserPayload.compact",
                    partial(
                        _fetch_build,
                        partial(CustomUser.objects.get, pk=user.pk),
                        UserPayload,
                        profile="compact",
                        context=context,
                    ),
                )
            )
    return scenarios


class UserPayloadParityTests(PayloadParityBase):
    def test_compact_matches_its_snapshot_with_and_without_picture(self) -> None:
        for measured in measure(_user_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_list_matches_its_snapshot(self) -> None:
        context = self.contexts()["token_alice"]
        scenario = (
            "users-many",
            "many:UserPayload.compact",
            partial(
                _fetch_build,
                partial(CustomUser.objects.order_by, "pk"),
                UserPayload,
                many=True,
                profile="compact",
                context=context,
            ),
        )
        for measured in measure([scenario]):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            UserPayload(profile="me")


def _review_many_scenarios(test: PayloadParityBase) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for profile in ReviewPayload.profiles:
        for prefetched in (True, False):
            for name, context in test.contexts().items():
                scenarios.append(
                    (
                        f"reviews/{profile}/prefetched={prefetched}/{name}",
                        f"many:ReviewPayload.{profile}",
                        partial(
                            _fetch_build,
                            partial(test.review_queryset, test.novel.slug, prefetched),
                            ReviewPayload,
                            many=True,
                            profile=profile,
                            context=context,
                        ),
                    )
                )
    return scenarios


def _review_one_scenarios(test: PayloadParityBase) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for profile in ReviewPayload.profiles:
        for review in (test.review, test.bare_review):
            for name, context in test.contexts().items():
                scenarios.append(
                    (
                        f"review/{profile}/{review.novel.slug}/{name}",
                        f"ReviewPayload.{profile}",
                        partial(
                            _fetch_build,
                            partial(
                                list_reviews_queryset(review.novel.slug).get,
                                pk=review.pk,
                            ),
                            ReviewPayload,
                            profile=profile,
                            context=context,
                        ),
                    )
                )
    return scenarios


class ReviewPayloadParityTests(PayloadParityBase):
    def test_many_matches_its_snapshot_for_every_profile_context_and_queryset(
        self,
    ) -> None:
        for measured in measure(_review_many_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_single_matches_its_snapshot_including_null_canonical_source(self) -> None:
        for measured in measure(_review_one_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_review_values_are_literal(self) -> None:
        # The timestamps are distinct, so swapping created_at and updated_at changes the output.
        context = self.contexts()["no_request"]
        review = list_reviews_queryset(self.novel.slug).get(pk=self.review.pk)
        card = ReviewPayload(profile="card", context=context).build(review)
        self.assertEqual(card["created_at"], "2026-03-04T10:00:00Z")
        detail = ReviewPayload(profile="detail", context=context).build(review)
        self.assertEqual(detail["created_at"], "2026-03-04T10:00:00Z")
        self.assertEqual(detail["updated_at"], "2026-03-09T18:30:00Z")
        self.assertEqual(detail["title"], "Très bien")
        self.assertEqual(detail["reaction_count"], 2)
        self.assertCountEqual(
            [reaction["reaction"] for reaction in detail["reactions"]],
            ["heart", "sparkle"],
        )
        # Bob reacted "heart" from his account: his own reaction, with its stored text.
        bob = ReviewPayload(profile="detail", context=self.contexts()["token_bob"])
        self.assertEqual(
            bob.build(review)["current_user_reaction"]["reaction"], "heart"
        )

    def test_null_canonical_title_and_null_picture_in_detail(self) -> None:
        context = self.contexts()["no_request"]
        built = ReviewPayload(profile="detail", context=context).build(
            list_reviews_queryset(self.bare.slug).get(pk=self.bare_review.pk)
        )
        self.assertIsNone(built["novel_title"])
        self.assertIsNone(built["user"]["profile_pic"])
        self.assertEqual(built["reactions"], [])
        self.assertIsNone(built["current_user_reaction"])

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ReviewPayload(profile="nope")


class ReactionPayloadParityTests(PayloadParityBase):
    def test_reactions_match_their_snapshot(self) -> None:
        scenarios: list[Scenario] = [
            (
                f"reaction/{index}",
                "ReactionPayload.default",
                partial(_build, ReactionPayload, reaction),
            )
            for index, reaction in enumerate(
                # The primary key is a UUID: order by creation (heart, then sparkle).
                ReviewReaction.objects.order_by("created_at"),
                start=1,
            )
        ]
        self.assertEqual(len(scenarios), 2)
        measured = measure(scenarios)
        self.assertEqual(
            [item.output["reaction"] for item in measured], ["heart", "sparkle"]
        )
        for item in measured:
            assert_snapshot(self, item, SHAPES, QUERIES, ITEMS)
