"""Characterization tests for the public-profiles domain (8 operations).

Written against the DRF implementation first, then kept green through the
Django Ninja port: every assertion pins the exact status, body and key
order the frontend sees (privacy matrix, pagination edges, pinning).

Frontend replay (``lncrawler-frontend/src/components/profile`` and
``PublicLibraryTab``): the header is a bare GET, tabs send
``{page, page_size}`` (20, library 24 or ``buildLibraryParams`` with
``folder``/``sort``/``search``/``languages``), friends sends
``page_size=100``, pins are bodyless POST/DELETE.
"""

import json
from datetime import timedelta
from typing import Any, ClassVar
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token

from auth_app.models import CustomUser
from lncrawler_api.models import (
    Chapter,
    NovelBookmark,
    NovelRating,
    ReadingHistory,
    Tag,
)
from lncrawler_api.models.comments_models import Comment, CommentVote
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.models.users_models import (
    Friendship,
    ProfilePinnedNovel,
    ReadingList,
)
from lncrawler_api.tests.helpers import make_novel, make_source, payload, set_adult


def token_key(user: CustomUser) -> str:
    token, _ = Token.objects.get_or_create(user=user)
    return token.key


def make_user(username: str, **kwargs: Any) -> CustomUser:
    kwargs.setdefault("email", f"{username}@example.com")
    kwargs.setdefault("password", "pw12345!")
    return CustomUser.objects.create_user(username=username, **kwargs)


HEADER_KEYS = [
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
]
PRIVACY_SECTIONS = [
    "library",
    "library_notes",
    "library_ratings",
    "reading_lists",
    "reviews",
    "comments",
    "stats",
    "reading_history",
    "friends",
]


class ProfileSetup(TestCase):
    def setUp(self) -> None:
        self.owner = make_user(
            "profowner",
            bio="Hello bio",
            social_links={
                "mal": "mymain",
                "website": "https://example.com",
                "discord": None,
                "bogus": "dropped",
            },
        )
        self.friend = make_user("proffriend")
        self.stranger = make_user("profstranger")
        Friendship.objects.create(
            requester=self.owner,
            addressee=self.friend,
            status=Friendship.ACCEPTED,
        )
        self.novel = make_novel("Alpha Title", "prof-alpha")
        source = self.novel.sources.first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        assert source is not None
        self.source = source
        self.other = make_novel("Beta Title", "prof-beta")
        self.adult = make_novel("Adult Title", "prof-adult")
        adult_source = self.adult.sources.first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        assert adult_source is not None
        set_adult(adult_source)

    def set_privacy(self, **sections: str) -> None:
        settings = dict(self.owner.privacy_settings or {})
        settings.update(sections)
        self.owner.privacy_settings = settings
        self.owner.save(update_fields=["privacy_settings"])

    def get_as(
        self, url: str, viewer: CustomUser | None, params: dict[str, Any] | None = None
    ) -> Any:
        if viewer is None:
            self.client.logout()
        else:
            self.client.force_login(viewer)
        return self.client.get(url, params or {})

    def bookmark(self, novel: Any, position: int = 0, **kwargs: Any) -> Any:
        return NovelBookmark.objects.create(
            user=self.owner, novel=novel, position=position, **kwargs
        )

    def add_history(self) -> Any:
        chapter1 = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://prof-alpha/1",
            title="Chapter 1",
            has_content=True,
        )
        chapter2 = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=2,
            url="http://prof-alpha/2",
            title="Chapter 2",
            has_content=True,
        )
        self.source.available_chapters_count = 5
        self.source.save(update_fields=["available_chapters_count"])
        return (
            ReadingHistory.objects.create(
                user=self.owner,
                novel=self.novel,
                source=self.source,
                current_chapter=chapter2,
                position=0.5,
            ),
            chapter1,
            chapter2,
        )


class PrivacyMatrixTests(ProfileSetup):
    SECTIONS: ClassVar[list[tuple[str, str, str]]] = [
        ("library", "library/", "This user's library is private."),
        ("reviews", "reviews/", "This user's reviews are private."),
        ("comments", "comments/", "This user's comments are private."),
        (
            "reading_lists",
            "reading-lists/",
            "This user's reading lists are private.",
        ),
        ("friends", "friends/", "This user's friends are private."),
    ]

    def test_viewer_by_section_by_privacy_matrix(self) -> None:
        viewers = [
            ("anonymous", None),
            ("stranger", self.stranger),
            ("friend", self.friend),
            ("owner", self.owner),
        ]
        for section, suffix, detail in self.SECTIONS:
            url = f"/users/profile/profowner/{suffix}"
            for level in ("public", "friends", "private"):
                self.set_privacy(**{section: level})
                for name, viewer in viewers:
                    with self.subTest(section=section, level=level, viewer=name):
                        response = self.get_as(url, viewer)
                        allowed = (
                            level == "public"
                            or (level == "friends" and name in ("friend", "owner"))
                            or name == "owner"
                        )
                        if allowed:
                            self.assertEqual(
                                response.status_code, 200, payload(response)
                            )
                        else:
                            self.assertEqual(response.status_code, 403)
                            self.assertEqual(
                                payload(response),
                                {"detail": detail, "code": "permission_denied"},
                            )

    def test_unknown_user_is_404_on_every_operation(self) -> None:
        for suffix in (
            "",
            "library/",
            "reviews/",
            "comments/",
            "reading-lists/",
            "friends/",
        ):
            with self.subTest(suffix=suffix):
                response = self.client.get(f"/users/profile/nosuchuserxyz/{suffix}")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    payload(response),
                    {
                        "detail": "No CustomUser matches the given query.",
                        "code": "not_found",
                    },
                )

    def test_username_lookup_is_case_sensitive(self) -> None:
        response = self.client.get("/users/profile/PROFOWNER/")
        self.assertEqual(response.status_code, 404)

    def test_invalid_token_is_401_on_header_and_tabs(self) -> None:
        for url in (
            "/users/profile/profowner/",
            "/users/profile/profowner/library/",
            "/users/profile/profowner/reviews/",
        ):
            with self.subTest(url=url):
                response = self.client.get(url, HTTP_AUTHORIZATION="Token deadbeef")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    payload(response),
                    {"detail": "Invalid token.", "code": "authentication_failed"},
                )
                self.assertEqual(response.headers.get("WWW-Authenticate"), "Token")


class PublicProfileHeaderTests(ProfileSetup):
    def test_header_shape_and_gating_for_anonymous(self) -> None:
        self.bookmark(self.novel)
        self.add_history()
        ProfilePinnedNovel.objects.create(user=self.owner, novel=self.other)
        self.set_privacy(stats="friends", reading_history="friends", friends="friends")

        response = self.client.get("/users/profile/profowner/")
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(list(body), HEADER_KEYS)
        self.assertEqual(body["username"], "profowner")
        self.assertEqual(body["bio"], "Hello bio")
        self.assertIsNone(body["profile_pic"])
        self.assertIsNone(body["banner"])
        self.assertEqual(
            body["social_links"],
            {"mal": "mymain", "website": "https://example.com"},
        )
        self.assertEqual(list(body["social_links"]), ["mal", "website"])
        self.assertEqual(body["friendship_status"], "none")
        self.assertIsNone(body["friendship_id"])
        self.assertIsNone(body["friend_count"])
        self.assertEqual(list(body["visibility"]), PRIVACY_SECTIONS)
        self.assertEqual(body["visibility"]["stats"], "private")
        self.assertEqual(body["visibility"]["library"], "private")
        self.assertEqual([n["slug"] for n in body["pinned_novels"]], ["prof-beta"])
        self.assertIsNone(body["pinned_novels"][0]["is_bookmarked"])
        self.assertIsNone(body["stats"])
        self.assertIsNone(body["currently_reading"])
        self.assertIsNone(body["top_genres"])
        self.assertIsNone(body["recent_reads"])

    def test_header_for_friend_sees_gated_sections(self) -> None:
        self.bookmark(self.novel, position=0)
        self.bookmark(self.other, position=1)
        self.add_history()
        action = Tag.objects.create(name="Action")
        drama = Tag.objects.create(name="Drama")
        self.source.tags.add(action, drama)
        other_source = self.other.sources.first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        assert other_source is not None
        other_source.tags.add(action)
        ProfilePinnedNovel.objects.create(user=self.owner, novel=self.other)
        NovelBookmark.objects.create(user=self.friend, novel=self.other)
        self.set_privacy(
            stats="friends",
            reading_history="friends",
            friends="friends",
            library="public",
        )

        response = self.get_as("/users/profile/profowner/", self.friend)
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(body["friendship_status"], "friends")
        self.assertEqual(body["friend_count"], 1)
        self.assertEqual(body["visibility"]["stats"], "public")
        self.assertEqual(
            body["stats"],
            {
                "chapters_read_count": 2,
                "chapters_not_read_yet_count": 3,
                "novels_count": 2,
            },
        )
        self.assertEqual(
            list(body["currently_reading"]),
            ["novel", "last_read_at", "current_chapter", "position", "source_slug"],
        )
        self.assertEqual(body["currently_reading"]["novel"]["slug"], "prof-alpha")
        self.assertEqual(body["currently_reading"]["current_chapter"], 2)
        self.assertEqual(body["currently_reading"]["position"], 0.5)
        self.assertEqual(
            body["currently_reading"]["source_slug"], self.source.source_slug
        )
        self.assertEqual(
            body["top_genres"],
            [{"name": "Action", "count": 2}, {"name": "Drama", "count": 1}],
        )
        self.assertEqual(len(body["recent_reads"]), 1)
        self.assertEqual(
            list(body["recent_reads"][0]),
            ["novel", "last_read_at", "current_chapter", "position"],
        )
        self.assertEqual(body["recent_reads"][0]["novel"]["slug"], "prof-alpha")
        # The friend bookmarked the pinned novel themselves.
        self.assertIs(body["pinned_novels"][0]["is_bookmarked"], True)

    def test_header_for_owner_sees_everything_even_when_private(self) -> None:
        self.bookmark(self.novel)
        self.add_history()
        # Default privacy is private everywhere (unset sections).
        response = self.get_as("/users/profile/profowner/", self.owner)
        body = payload(response)
        self.assertEqual(body["friendship_status"], "self")
        self.assertEqual(body["friend_count"], 1)
        self.assertIsNotNone(body["stats"])
        self.assertIsNotNone(body["currently_reading"])
        self.assertEqual(body["top_genres"], [])
        self.assertEqual(len(body["recent_reads"]), 1)

    def test_header_friendship_statuses(self) -> None:
        url = "/users/profile/profowner/"
        # Authenticated stranger: none.
        body = payload(self.get_as(url, self.stranger))
        self.assertEqual(body["friendship_status"], "none")
        self.assertIsNone(body["friendship_id"])

        # Outgoing pending (viewer -> owner): request_sent, no id.
        Friendship.objects.create(requester=self.stranger, addressee=self.owner)
        body = payload(self.get_as(url, self.stranger))
        self.assertEqual(body["friendship_status"], "request_sent")
        self.assertIsNone(body["friendship_id"])
        Friendship.objects.filter(requester=self.stranger).delete()

        # Incoming pending (owner -> viewer): request_received + id.
        pending = Friendship.objects.create(
            requester=self.owner, addressee=self.stranger
        )
        body = payload(self.get_as(url, self.stranger))
        self.assertEqual(body["friendship_status"], "request_received")
        self.assertEqual(body["friendship_id"], str(pending.id))

    def test_header_defaults_for_bare_user(self) -> None:
        make_user("bareprof")
        body = payload(self.client.get("/users/profile/bareprof/"))
        self.assertEqual(body["bio"], "")
        self.assertEqual(body["social_links"], {})
        self.assertEqual(body["pinned_novels"], [])
        self.assertIsNone(body["profile_pic"])
        self.assertIsNone(body["banner"])

    def test_header_adult_pinned_and_reads_hidden_from_anonymous(self) -> None:
        ProfilePinnedNovel.objects.create(user=self.owner, novel=self.adult)
        ProfilePinnedNovel.objects.create(user=self.owner, novel=self.novel)
        adult_source = self.adult.sources.first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        assert adult_source is not None
        ReadingHistory.objects.create(
            user=self.owner, novel=self.adult, source=adult_source, position=0.25
        )
        self.set_privacy(reading_history="public", stats="public")

        body = payload(self.client.get("/users/profile/profowner/"))
        self.assertEqual([n["slug"] for n in body["pinned_novels"]], ["prof-alpha"])
        self.assertEqual(body["recent_reads"], [])
        self.assertIsNone(body["currently_reading"])

    def test_header_wrong_method_and_ignored_query(self) -> None:
        response = self.client.post("/users/profile/profowner/")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(
            payload(response),
            {"detail": 'Method "POST" not allowed.', "code": "method_not_allowed"},
        )
        # Query params are not validated on the unpaginated header.
        response = self.client.get("/users/profile/profowner/", {"page": "abc"})
        self.assertEqual(response.status_code, 200)


class ProfileLibraryTabTests(ProfileSetup):
    def setUp(self) -> None:
        super().setUp()
        self.set_privacy(
            library="public", library_notes="private", library_ratings="private"
        )
        self.bookmark(self.other, position=1, note=" beta note ")
        self.bookmark(self.novel, position=0, note="alpha note")
        NovelRating.objects.create(novel=self.other, user=self.owner, rating=4)
        self.add_history()

    def test_frontend_replay_custom_sort_envelope(self) -> None:
        # buildLibraryParams: search/folder/sort undefined are omitted by
        # orval unless set; PublicLibraryTab always sends folder+sort here.
        params: dict[str, Any] = {
            "page": 1,
            "page_size": 24,
            "folder": "all",
            "sort": "custom",
        }
        response = self.client.get("/users/profile/profowner/library/", params)
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(
            list(body),
            ["folders", "sort", "count", "next", "previous", "total_pages", "results"],
        )
        self.assertEqual(body["sort"], "custom")
        self.assertEqual(body["folders"], [])
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(
            [item["slug"] for item in body["results"]], ["prof-alpha", "prof-beta"]
        )
        # Notes/ratings are private sections: hidden even with a note stored.
        for item in body["results"]:
            self.assertIsNone(item["note"])
            self.assertIsNone(item["user_rating"])
            self.assertIsNone(item["reading_history"])
            self.assertIs(item["is_bookmarked"], False)

    def test_notes_and_ratings_visible_to_friend_when_friends_only(self) -> None:
        self.set_privacy(library_notes="friends", library_ratings="friends")
        response = self.get_as("/users/profile/profowner/library/", self.friend)
        by_slug = {item["slug"]: item for item in payload(response)["results"]}
        self.assertEqual(by_slug["prof-alpha"]["note"], "alpha note")
        self.assertEqual(by_slug["prof-beta"]["note"], " beta note ")
        self.assertEqual(by_slug["prof-beta"]["user_rating"], 4)
        self.assertIsNone(by_slug["prof-alpha"]["user_rating"])

        response = self.get_as("/users/profile/profowner/library/", self.stranger)
        for item in payload(response)["results"]:
            self.assertIsNone(item["note"])
            self.assertIsNone(item["user_rating"])

    def test_title_sort_paginates_and_rating_falls_back_when_hidden(self) -> None:
        url = "/users/profile/profowner/library/"
        page_one: dict[str, Any] = {"sort": "title", "page": 1, "page_size": 1}
        first = payload(self.client.get(url, page_one))
        self.assertEqual(first["total_pages"], 2)
        self.assertIsNotNone(first["next"])
        page_two: dict[str, Any] = {"sort": "title", "page": 2, "page_size": 1}
        second = payload(self.client.get(url, page_two))
        self.assertEqual(
            [first["results"][0]["slug"], second["results"][0]["slug"]],
            ["prof-alpha", "prof-beta"],
        )
        self.assertIsNone(first["previous"])
        self.assertIsNotNone(second["previous"])

        # sort=rating with ratings private becomes custom (unpaginated):
        # page 2 is then invalid, and the effective sort reports custom.
        rated = payload(self.client.get(url, {"sort": "rating"}))
        self.assertEqual(rated["sort"], "custom")
        rating_page_two: dict[str, Any] = {"sort": "rating", "page": 2}
        self.assertEqual(self.client.get(url, rating_page_two).status_code, 404)

    def test_library_query_validation_errors(self) -> None:
        url = "/users/profile/profowner/library/"
        cases: list[tuple[dict[str, str], dict[str, list[str]]]] = [
            (
                {"sort": "bogus"},
                {"sort": ['"bogus" is not a valid choice.']},
            ),
            (
                {"folder": "bogus"},
                {"folder": ["folder must be 'all', 'unfiled' or a folder id."]},
            ),
            ({"folder": " "}, {"folder": ["This field may not be blank."]}),
            ({"languages": "zz"}, {"languages": ["Unsupported language: zz."]}),
            ({"page": "abc"}, {"page": ["Must be a positive integer."]}),
            ({"page": "0"}, {"page": ["Must be a positive integer."]}),
            ({"page_size": "101"}, {"page_size": ["Must be at most 100."]}),
            ({"page_size": "1_0"}, {"page_size": ["Must be a positive integer."]}),
        ]
        for params, errors in cases:
            with self.subTest(params=params):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 400, payload(response))
                body = payload(response)
                self.assertEqual(body["code"], "invalid")
                self.assertEqual(body["errors"], errors)
                self.assertEqual(body["detail"], next(iter(errors.values()))[0])

    def test_library_search_folder_and_languages(self) -> None:
        url = "/users/profile/profowner/library/"
        found = payload(self.client.get(url, {"search": "Alpha"}))
        self.assertEqual([i["slug"] for i in found["results"]], ["prof-alpha"])
        unfiled = payload(self.client.get(url, {"folder": "unfiled"}))
        self.assertEqual(unfiled["count"], 2)
        # Repeated + comma languages both parse (en is the source language).
        for query in ("?languages=en&languages=fr", "?languages=en,fr"):
            with self.subTest(query=query):
                response = self.client.get(url + query)
                self.assertEqual(response.status_code, 200, payload(response))
                self.assertEqual(payload(response)["count"], 2)

    def test_library_past_last_page_is_404(self) -> None:
        past_end: dict[str, Any] = {"sort": "title", "page": 999}
        response = self.client.get("/users/profile/profowner/library/", past_end)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response), {"detail": "Invalid page.", "code": "not_found"}
        )


class ProfileReviewsTabTests(ProfileSetup):
    def setUp(self) -> None:
        super().setUp()
        self.set_privacy(reviews="public")
        self.review_old = Review.objects.create(
            novel=self.novel, user=self.owner, title="Old", content="Old body", rating=3
        )
        self.review_new = Review.objects.create(
            novel=self.other, user=self.owner, title="New", content="New body", rating=5
        )
        base = timezone.now()
        Review.objects.filter(pk=self.review_old.pk).update(
            created_at=base - timedelta(days=1)
        )
        Review.objects.filter(pk=self.review_new.pk).update(created_at=base)
        self.adult_review = Review.objects.create(
            novel=self.adult, user=self.owner, title="Adult", content="X", rating=4
        )

    def test_reviews_envelope_order_and_reactions(self) -> None:
        ReviewReaction.objects.create(
            review=self.review_new, ip_address="127.0.0.1", reaction="heart"
        )
        url = "/users/profile/profowner/reviews/"
        response = self.client.get(url, {"page": 1, "page_size": 20})
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(
            list(body), ["count", "next", "previous", "total_pages", "results"]
        )
        # Adult review hidden from anonymous; newest first.
        self.assertEqual(
            [item["id"] for item in body["results"]],
            [str(self.review_new.id), str(self.review_old.id)],
        )
        new = body["results"][0]
        self.assertEqual(new["title"], "New")
        self.assertEqual(new["novel_slug"], "prof-beta")
        self.assertEqual(new["novel_title"], "Beta Title")
        self.assertEqual(new["user"]["username"], "profowner")
        self.assertEqual(new["reaction_count"], 1)
        self.assertEqual(new["reactions"][0]["reaction"], "heart")
        # Anonymous viewer matches the IP-keyed reaction.
        self.assertEqual(new["current_user_reaction"]["reaction"], "heart")

        # An authenticated stranger does not inherit the IP reaction.
        # (Signed-in viewers also see the adult review, so pick by id.)
        response = self.get_as(url, self.stranger)
        by_id = {item["id"]: item for item in payload(response)["results"]}
        self.assertIsNone(by_id[str(self.review_new.id)]["current_user_reaction"])
        # Their own user-keyed reaction is reported instead.
        ReviewReaction.objects.create(
            review=self.review_new,
            user=self.stranger,
            ip_address="127.0.0.1",
            reaction="laugh",
        )
        response = self.get_as(url, self.stranger)
        item = {i["id"]: i for i in payload(response)["results"]}[
            str(self.review_new.id)
        ]
        self.assertEqual(item["current_user_reaction"]["reaction"], "laugh")
        self.assertEqual(item["reaction_count"], 2)

    def test_reviews_adult_visible_to_signed_in_viewer(self) -> None:
        body = payload(self.get_as("/users/profile/profowner/reviews/", self.stranger))
        self.assertEqual(body["count"], 3)

    def test_reviews_pagination_edges(self) -> None:
        url = "/users/profile/profowner/reviews/"
        too_big = self.client.get(url, {"page_size": 51})
        self.assertEqual(too_big.status_code, 400)
        self.assertEqual(
            payload(too_big)["errors"], {"page_size": ["Must be at most 50."]}
        )
        self.assertEqual(self.client.get(url, {"page": "abc"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"page": 999}).status_code, 404)


class ProfileCommentsTabTests(ProfileSetup):
    def setUp(self) -> None:
        super().setUp()
        self.set_privacy(comments="public")
        self.chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://prof-alpha/c1",
            title="Chapter 1",
            has_content=True,
        )

    def test_comments_targets_nesting_and_votes(self) -> None:
        novel_root = Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            novel=self.novel,
            message="novel root",
        )
        reply = Comment.objects.create(
            user=self.friend,
            author_name="proffriend",
            novel=self.novel,
            parent=novel_root,
            message="a reply",
        )
        chapter_root = Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            chapter=self.chapter,
            message="chapter root",
        )
        CommentVote.objects.create(comment=reply, user=self.stranger, vote_type="down")
        ReadingHistory.objects.create(
            user=self.stranger,
            novel=self.novel,
            source=make_source(self.novel, title="Viewer's Title"),
        )

        response = self.get_as("/users/profile/profowner/comments/", self.stranger)
        self.assertEqual(response.status_code, 200, payload(response))
        by_id = {item["id"]: item for item in payload(response)["results"]}
        item = by_id[str(novel_root.id)]
        self.assertEqual(
            list(item),
            [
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
                "target_type",
                "target_title",
                "target_slug",
                "target_novel_slug",
                "target_source_slug",
                "target_chapter_number",
            ],
        )
        self.assertEqual(item["target_type"], "novel")
        self.assertEqual(item["target_slug"], "prof-alpha")
        self.assertEqual(item["target_title"], "Viewer's Title")
        self.assertIsNone(item["target_source_slug"])
        self.assertIsNone(item["target_chapter_number"])
        self.assertEqual(item["replies"][0]["id"], str(reply.id))
        self.assertEqual(item["replies"][0]["user_vote"], "down")
        self.assertEqual(item["replies"][0]["user"]["username"], "proffriend")

        chapter_item = by_id[str(chapter_root.id)]
        self.assertEqual(chapter_item["target_type"], "chapter")
        self.assertEqual(chapter_item["target_title"], "Chapter 1")
        self.assertEqual(chapter_item["target_novel_slug"], "prof-alpha")
        self.assertEqual(chapter_item["target_source_slug"], self.source.source_slug)
        self.assertEqual(chapter_item["target_chapter_number"], 1)
        self.assertIsNone(chapter_item["target_slug"])

    def test_comments_adult_excluded_and_pagination(self) -> None:
        Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            novel=self.adult,
            message="adult comment",
        )
        Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            novel=self.novel,
            message="plain comment",
        )
        url = "/users/profile/profowner/comments/"
        body = payload(self.client.get(url, {"page": 1, "page_size": 20}))
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["results"][0]["message"], "plain comment")

        self.assertEqual(
            payload(self.client.get(url, {"page_size": 101}))["errors"],
            {"page_size": ["Must be at most 100."]},
        )
        self.assertEqual(self.client.get(url, {"page": 999}).status_code, 404)
        self.assertEqual(self.client.get(url, {"page": 0}).status_code, 400)


class ProfileReadingListsTabTests(ProfileSetup):
    def setUp(self) -> None:
        super().setUp()
        self.set_privacy(reading_lists="public")
        self.public_list = ReadingList.objects.create(
            user=self.owner, title="Public list", is_public=True
        )
        self.private_list = ReadingList.objects.create(
            user=self.owner, title="Private list", is_public=False
        )
        base = timezone.now()
        ReadingList.objects.filter(pk=self.public_list.pk).update(
            updated_at=base - timedelta(days=1)
        )
        ReadingList.objects.filter(pk=self.private_list.pk).update(updated_at=base)

    def test_reading_lists_visibility_and_card(self) -> None:
        from lncrawler_api.models.users_models import ReadingListItem

        ReadingListItem.objects.create(
            reading_list=self.public_list, novel=self.novel, position=0
        )
        url = "/users/profile/profowner/reading-lists/"
        body = payload(self.client.get(url, {"page": 1, "page_size": 20}))
        self.assertEqual(body["count"], 1)
        card = body["results"][0]
        self.assertEqual(card["title"], "Public list")
        self.assertIsNone(card["user_role"])
        self.assertEqual(card["items_count"], 1)
        self.assertEqual(card["items_ids"], [str(self.novel.id)])
        self.assertEqual(card["first_item"]["novel"]["id"], str(self.novel.id))
        self.assertEqual(card["collaborators"], [])

        owner_body = payload(self.get_as(url, self.owner))
        self.assertEqual(owner_body["count"], 2)
        self.assertEqual(
            [item["title"] for item in owner_body["results"]],
            ["Private list", "Public list"],
        )
        self.assertEqual(owner_body["results"][1]["user_role"], "owner")

    def test_reading_lists_pagination_edges(self) -> None:
        url = "/users/profile/profowner/reading-lists/"
        response = self.client.get(url, {"page_size": 101})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"], {"page_size": ["Must be at most 100."]}
        )
        self.assertEqual(self.client.get(url, {"page": 999}).status_code, 404)


class ProfileFriendsTabTests(ProfileSetup):
    def test_friends_list_order_shape_and_pagination(self) -> None:
        self.set_privacy(friends="public")
        other = make_user("profaardvark")
        Friendship.objects.create(
            requester=other, addressee=self.owner, status=Friendship.ACCEPTED
        )
        Friendship.objects.create(requester=self.owner, addressee=self.stranger)
        url = "/users/profile/profowner/friends/"
        # Frontend FriendsSection sends page_size=100 with no page.
        response = self.client.get(url, {"page_size": 100})
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(
            [item["username"] for item in body["results"]],
            ["profaardvark", "proffriend"],
        )
        self.assertEqual(list(body["results"][0]), ["id", "username", "profile_pic"])
        self.assertIsNone(body["results"][0]["profile_pic"])
        self.assertEqual(body["count"], 2)

        self.assertEqual(
            payload(self.client.get(url, {"page_size": 101}))["errors"],
            {"page_size": ["Must be at most 100."]},
        )
        self.assertEqual(self.client.get(url, {"page": 999}).status_code, 404)
        self.assertEqual(self.client.get(url, {"page": "x"}).status_code, 400)


class PinnedNovelTests(ProfileSetup):
    def url(self, novel_id: Any) -> str:
        return f"/users/profile/pinned/{novel_id}/"

    def test_anonymous_is_401_with_www_authenticate(self) -> None:
        for method in ("post", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.url(self.novel.id))
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    payload(response),
                    {
                        "detail": "Authentication credentials were not provided.",
                        "code": "not_authenticated",
                    },
                )
                self.assertEqual(response.headers.get("WWW-Authenticate"), "Token")

    def test_invalid_token_is_401(self) -> None:
        response = self.client.post(
            self.url(self.novel.id), HTTP_AUTHORIZATION="Token deadbeef"
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            payload(response),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )

    def test_unknown_and_malformed_novel_id(self) -> None:
        self.client.force_login(self.owner)
        missing = uuid4()
        for method in ("post", "delete"):
            with self.subTest(method=method, kind="unknown"):
                response = getattr(self.client, method)(self.url(missing))
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    payload(response),
                    {
                        "detail": "No Novel matches the given query.",
                        "code": "not_found",
                    },
                )
        for method in ("post", "delete"):
            with self.subTest(method=method, kind="malformed"):
                response = getattr(self.client, method)(
                    "/users/profile/pinned/not-a-uuid/"
                )
                self.assertEqual(response.status_code, 404, payload(response) or b"")

    def test_pin_create_duplicate_and_body_ignored(self) -> None:
        self.client.force_login(self.owner)
        # The frontend sends no body; DRF never reads one, so even a
        # malformed body is ignored.
        created = self.client.post(
            self.url(self.novel.id),
            data="this is not json",
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, payload(created))
        body = payload(created)
        self.assertEqual(list(body), ["id", "novel", "position", "created_at"])
        self.assertEqual(str(body["novel"]), str(self.novel.id))
        self.assertEqual(body["position"], 0)

        again = self.client.post(
            self.url(self.novel.id),
            data=json.dumps(["not", "an", "object"]),
            content_type="application/json",
        )
        self.assertEqual(again.status_code, 200, payload(again))
        self.assertEqual(payload(again)["id"], body["id"])
        self.assertEqual(ProfilePinnedNovel.objects.filter(user=self.owner).count(), 1)

    def test_pin_with_token_auth(self) -> None:
        response = self.client.post(
            self.url(self.novel.id),
            HTTP_AUTHORIZATION=f"Token {token_key(self.owner)}",
        )
        self.assertEqual(response.status_code, 201, payload(response))

    def test_pin_limit_and_duplicate_at_limit(self) -> None:
        self.client.force_login(self.owner)
        novels = [self.novel, self.other, self.adult] + [
            make_novel(f"Extra {i}", f"prof-extra-{i}") for i in range(4)
        ]
        for novel in novels[:6]:
            response = self.client.post(self.url(novel.id))
            self.assertEqual(response.status_code, 201, payload(response))

        refused = self.client.post(self.url(novels[6].id))
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(
            payload(refused),
            {"detail": "You can pin at most 6 novels.", "code": "invalid"},
        )
        self.assertEqual(ProfilePinnedNovel.objects.filter(user=self.owner).count(), 6)
        self.assertFalse(
            ProfilePinnedNovel.objects.filter(user=self.owner, novel=novels[6]).exists()
        )

        # Re-pinning an already pinned novel at the limit is a 200, not a 400.
        duplicate = self.client.post(self.url(novels[0].id))
        self.assertEqual(duplicate.status_code, 200, payload(duplicate))

    def test_unpin_is_204_and_idempotent(self) -> None:
        self.client.force_login(self.owner)
        ProfilePinnedNovel.objects.create(user=self.owner, novel=self.novel)
        removed = self.client.delete(self.url(self.novel.id))
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")
        self.assertFalse(
            ProfilePinnedNovel.objects.filter(
                user=self.owner, novel=self.novel
            ).exists()
        )
        again = self.client.delete(self.url(self.novel.id))
        self.assertEqual(again.status_code, 204)
        self.assertEqual(again.content, b"")

    def test_get_on_pinned_is_405(self) -> None:
        self.client.force_login(self.owner)
        response = self.client.get(self.url(self.novel.id))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(
            payload(response),
            {"detail": 'Method "GET" not allowed.', "code": "method_not_allowed"},
        )
        self.assertIn("POST", response.headers.get("Allow", ""))
        self.assertIn("DELETE", response.headers.get("Allow", ""))


class NestedKeyOrderTests(ProfileSetup):
    """Nested payload key order matches the DRF serializer field order."""

    def test_nested_key_orders(self) -> None:
        self.set_privacy(
            library="public",
            reviews="public",
            reading_lists="public",
            reading_history="public",
            stats="public",
        )
        self.bookmark(self.novel)
        self.add_history()
        ProfilePinnedNovel.objects.create(user=self.owner, novel=self.other)
        Review.objects.create(
            novel=self.novel, user=self.owner, title="T", content="C", rating=4
        )
        ReadingList.objects.create(user=self.owner, title="L", is_public=True)
        header = payload(self.client.get("/users/profile/profowner/"))
        self.assertEqual(
            list(header["pinned_novels"][0]),
            [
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
        )
        self.assertEqual(
            list(header["stats"]),
            ["chapters_read_count", "chapters_not_read_yet_count", "novels_count"],
        )
        library = payload(self.client.get("/users/profile/profowner/library/"))
        self.assertEqual(
            list(library["results"][0]),
            [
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
        )
        reviews = payload(self.client.get("/users/profile/profowner/reviews/"))
        self.assertEqual(
            list(reviews["results"][0]),
            [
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
        )
        lists = payload(self.client.get("/users/profile/profowner/reading-lists/"))
        self.assertEqual(
            list(lists["results"][0]),
            [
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
        )
