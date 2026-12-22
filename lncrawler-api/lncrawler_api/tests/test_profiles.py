"""Characterization tests for the public-profiles domain (8 operations).

Pinned to the published API first, then kept green through the
Django Ninja port: every assertion pins the exact status, body and key
order the frontend sees (privacy matrix, pagination edges, pinning).

Frontend replay (``lncrawler-frontend/src/components/profile`` and
``PublicLibraryTab``): the header is a bare GET, tabs send
``{page, page_size}`` (20, library 24 or ``buildLibraryParams`` with
``folder``/``sort``/``search``/``languages``), friends sends
``page_size=100``, pins are bodyless POST/DELETE.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from uuid import UUID, uuid4

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.models import (
    Author,
    Chapter,
    ExternalSource,
    Novel,
    NovelBookmark,
    NovelFromSource,
    NovelRating,
    ReadingHistory,
    Tag,
)
from lncrawler_api.models.comments_models import Comment, CommentVote
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.models.users_models import (
    Friendship,
    LibraryFolder,
    ProfilePinnedNovel,
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.tests.helpers import (
    assert_same_json,
    make_novel,
    make_source,
    payload,
    set_adult,
)


def token_key(user: CustomUser) -> str:
    token, _ = ApiToken.objects.get_or_create(user=user)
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
        cases: list[tuple[dict[str, str | list[str]], dict[str, list[str]]]] = [
            (
                {"sort": "bogus"},
                {"sort": ['"bogus" is not a valid choice.']},
            ),
            (
                # Only an empty sort is absent; a blank-looking one is not a choice (as on dev).
                {"sort": " "},
                {"sort": ['" " is not a valid choice.']},
            ),
            (
                {"folder": "bogus"},
                {"folder": ["folder must be 'all', 'unfiled' or a folder id."]},
            ),
            (
                # Folder keywords are lower-case only: "ALL" is not a folder id.
                {"folder": "ALL"},
                {"folder": ["folder must be 'all', 'unfiled' or a folder id."]},
            ),
            ({"folder": " "}, {"folder": ["This field may not be blank."]}),
            ({"search": "a\x00b"}, {"search": ["Null characters are not allowed."]}),
            ({"languages": "zz"}, {"languages": ["Unsupported language: zz."]}),
            (
                # First error wins across repeated values: the NUL comes before "xx".
                {"languages": ["\x00", "xx"]},
                {"languages": ["Null characters are not allowed."]},
            ),
            ({"page": "abc"}, {"page": ["Must be a positive integer."]}),
            ({"page": "0"}, {"page": ["Must be a positive integer."]}),
            ({"page_size": "101"}, {"page_size": ["Must be at most 100."]}),
            ({"page_size": "1_0"}, {"page_size": ["Must be a positive integer."]}),
        ]
        for params, errors in cases:
            with self.subTest(params=params):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": next(iter(errors.values()))[0],
                        "code": "invalid",
                        "errors": errors,
                    },
                )

    def test_library_padded_folder_succeeds_like_unfiled(self) -> None:
        url = "/users/profile/profowner/library/"
        # The folder is stripped before matching: " unfiled " is "unfiled".
        padded = self.client.get(url, {"folder": " unfiled "})
        self.assertEqual(padded.status_code, 200, payload(padded))
        self.assertEqual(payload(padded)["count"], 2)
        self.assertEqual(
            payload(padded), payload(self.client.get(url, {"folder": "unfiled"}))
        )

    def test_library_query_is_validated_before_the_owner_lookup(self) -> None:
        # Query validation runs before the view: a bad sort on a missing user is a 400.
        response = self.client.get(
            "/users/profile/nobody-here/library/", {"sort": "bogus"}
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": '"bogus" is not a valid choice.',
                "code": "invalid",
                "errors": {"sort": ['"bogus" is not a valid choice.']},
            },
        )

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
        # The frontend sends no body; the published API never read one, so even a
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
    """Nested payload key order matches the published field order."""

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


class PendingStaffDiscoverableMatrixTests(ProfileSetup):
    """Review rows the original matrix lacked: pending-friend viewers
    (request sent and request received), a staff viewer, and an owner
    with ``discoverable=False``. ``privacy.can_view`` has no staff
    bypass and the profile lookup has no discoverable filter, so staff
    and pending viewers are gated exactly like strangers, and a
    non-discoverable owner still resolves (only user search hides them).
    """

    def _assert_public_only_matrix(self, viewers: list[tuple[str, CustomUser]]) -> None:
        for section, suffix, detail in PrivacyMatrixTests.SECTIONS:
            url = f"/users/profile/profowner/{suffix}"
            for level in ("public", "friends", "private"):
                self.set_privacy(**{section: level})
                for name, viewer in viewers:
                    with self.subTest(section=section, level=level, viewer=name):
                        response = self.get_as(url, viewer)
                        if level == "public":
                            self.assertEqual(
                                response.status_code, 200, payload(response)
                            )
                        else:
                            self.assertEqual(response.status_code, 403)
                            self.assertEqual(
                                payload(response),
                                {"detail": detail, "code": "permission_denied"},
                            )

    def _pending_viewers(self) -> tuple[CustomUser, CustomUser, Any]:
        sent = make_user("profsent")
        sent_row = Friendship.objects.create(requester=sent, addressee=self.owner)
        received = make_user("profrecv")
        received_row = Friendship.objects.create(
            requester=self.owner, addressee=received
        )
        return sent, received, (sent_row, received_row)

    def test_pending_friend_viewers_matrix(self) -> None:
        sent, received, _rows = self._pending_viewers()
        self._assert_public_only_matrix(
            [("request_sent", sent), ("request_received", received)]
        )

    def _pending_header_body(self, viewer: CustomUser) -> Any:
        self.bookmark(self.novel)
        self.add_history()
        self.set_privacy(stats="friends", reading_history="friends", friends="friends")
        return payload(self.get_as("/users/profile/profowner/", viewer))

    def _assert_pending_header_gated(
        self, body: Any, status: str, friendship_id: str | None
    ) -> None:
        self.assertEqual(body["friendship_status"], status)
        self.assertEqual(body["friendship_id"], friendship_id)
        self.assertEqual(body["visibility"]["stats"], "private")
        self.assertEqual(body["visibility"]["reading_history"], "private")
        self.assertEqual(body["visibility"]["friends"], "private")
        self.assertIsNone(body["friend_count"])
        self.assertIsNone(body["stats"])
        self.assertIsNone(body["currently_reading"])
        self.assertIsNone(body["top_genres"])
        self.assertIsNone(body["recent_reads"])

    # One header GET per test: QueryGuard counts the repeated
    # are_friends statement across requests within a single test.
    def test_pending_sent_header_gating(self) -> None:
        sent, _received, _rows = self._pending_viewers()
        body = self._pending_header_body(sent)
        self._assert_pending_header_gated(body, "request_sent", None)

    def test_pending_received_header_gating(self) -> None:
        _sent, received, (_sent_row, received_row) = self._pending_viewers()
        body = self._pending_header_body(received)
        self._assert_pending_header_gated(
            body, "request_received", str(received_row.id)
        )

    def test_accepted_friend_header_control(self) -> None:
        body = self._pending_header_body(self.friend)
        self.assertEqual(body["friendship_status"], "friends")
        self.assertEqual(body["friend_count"], 1)
        self.assertIsNotNone(body["stats"])
        self.assertIsNotNone(body["currently_reading"])

    def test_staff_viewer_has_no_bypass(self) -> None:
        staff = make_user("profstaff", is_staff=True, is_superuser=True)
        self.bookmark(self.novel)
        self.add_history()
        self._assert_public_only_matrix([("staff", staff)])
        self.set_privacy(stats="friends", reading_history="friends", friends="friends")
        body = payload(self.get_as("/users/profile/profowner/", staff))
        self.assertEqual(body["friendship_status"], "none")
        self.assertIsNone(body["friendship_id"])
        self.assertEqual(body["visibility"]["stats"], "private")
        self.assertIsNone(body["friend_count"])
        self.assertIsNone(body["stats"])
        self.assertIsNone(body["currently_reading"])
        self.assertIsNone(body["recent_reads"])

    def test_discoverable_false_owner_still_resolves(self) -> None:
        self.owner.discoverable = False
        self.owner.save(update_fields=["discoverable"])
        header = payload(self.client.get("/users/profile/profowner/"))
        self.assertEqual(header["username"], "profowner")
        viewers = [
            ("anonymous", None),
            ("stranger", self.stranger),
            ("friend", self.friend),
            ("owner", self.owner),
        ]
        for section, suffix, detail in PrivacyMatrixTests.SECTIONS:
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
                            self.assertEqual(payload(response)["detail"], detail)


class AdultFilteringProfileTabsTests(ProfileSetup):
    """Adult filtering on the profile library and comments tabs:
    anonymous and ``show_r18=no`` hide adult items, ``blur`` still
    shows them (the frontend blurs covers), ``yes`` shows them."""

    def setUp(self) -> None:
        super().setUp()
        self.set_privacy(library="public", comments="public")
        self.folder = LibraryFolder.objects.create(
            user=self.owner, name="Adult folder", position=0
        )
        self.bookmark(self.adult, position=0, folder=self.folder)
        self.bookmark(self.novel, position=1)
        self.bookmark(self.other, position=2)

    def _library_as(self, viewer: CustomUser | None) -> Any:
        return payload(self.get_as("/users/profile/profowner/library/", viewer))

    def _set_show_r18(self, value: str) -> None:
        self.stranger.show_r18 = value
        self.stranger.save(update_fields=["show_r18"])

    def test_library_tab_adult_filtering_by_viewer_setting(self) -> None:
        plain = ["prof-alpha", "prof-beta"]
        everything = ["prof-adult", "prof-alpha", "prof-beta"]
        cases: list[tuple[str, CustomUser | None, list[str], int]] = [
            ("anonymous", None, plain, 0),
            ("show_r18_no", self.stranger, plain, 0),
            ("show_r18_blur", self.stranger, everything, 1),
            ("show_r18_yes", self.stranger, everything, 1),
        ]
        for name, viewer, slugs, folder_count in cases:
            self._set_show_r18(name.removeprefix("show_r18_") if viewer else "no")
            with self.subTest(viewer=name):
                body = self._library_as(viewer)
                self.assertEqual([i["slug"] for i in body["results"]], slugs)
                self.assertEqual(body["count"], len(slugs))
                self.assertEqual(
                    body["folders"],
                    [
                        {
                            "id": str(self.folder.id),
                            "name": "Adult folder",
                            "count": folder_count,
                        }
                    ],
                )

    def test_comments_tab_chapter_target_adult_filtering(self) -> None:
        adult_source = self.adult.sources.first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        assert adult_source is not None
        adult_chapter = Chapter.objects.create(
            novel_from_source=adult_source,
            chapter_id=1,
            url="http://prof-adult/1",
            title="Adult Chapter 1",
            has_content=True,
        )
        alpha_chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://prof-alpha/c1",
            title="Chapter 1",
            has_content=True,
        )
        Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            novel=self.adult,
            message="adult novel comment",
        )
        Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            chapter=adult_chapter,
            message="adult chapter comment",
        )
        Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            chapter=alpha_chapter,
            message="plain chapter comment",
        )
        Comment.objects.create(
            user=self.owner,
            author_name="profowner",
            novel=self.novel,
            message="plain novel comment",
        )
        url = "/users/profile/profowner/comments/"
        plain = {"plain chapter comment", "plain novel comment"}
        everything = plain | {"adult novel comment", "adult chapter comment"}
        cases: list[tuple[str, CustomUser | None, set[str]]] = [
            ("anonymous", None, plain),
            ("show_r18_no", self.stranger, plain),
            ("show_r18_blur", self.stranger, everything),
            ("show_r18_yes", self.stranger, everything),
        ]
        for name, viewer, messages in cases:
            self._set_show_r18(name.removeprefix("show_r18_") if viewer else "no")
            with self.subTest(viewer=name):
                body = payload(self.get_as(url, viewer))
                self.assertEqual(body["count"], len(messages))
                self.assertEqual(
                    {item["message"] for item in body["results"]}, messages
                )
                if messages == everything:
                    adult_item = next(
                        item
                        for item in body["results"]
                        if item["message"] == "adult chapter comment"
                    )
                    self.assertEqual(adult_item["target_type"], "chapter")
                    self.assertEqual(adult_item["target_title"], "Adult Chapter 1")
                    self.assertEqual(adult_item["target_novel_slug"], "prof-adult")
                    self.assertEqual(adult_item["target_chapter_number"], 1)
                    self.assertIsNone(adult_item["target_slug"])


class TokenViewerProfileTests(ProfileSetup):
    """A valid ``Token`` viewer counts as that user (owner/friend),
    exactly like a session login, on the header and on tabs."""

    def _token_get(self, url: str, user: CustomUser) -> Any:
        self.client.logout()
        return self.client.get(url, HTTP_AUTHORIZATION=f"Token {token_key(user)}")

    # Header and library in separate tests: QueryGuard counts the
    # repeated are_friends statement across requests in one test.
    def test_token_friend_on_header(self) -> None:
        self.bookmark(self.novel)
        self.add_history()
        self.set_privacy(stats="friends", reading_history="friends", friends="friends")
        header = payload(self._token_get("/users/profile/profowner/", self.friend))
        self.assertEqual(header["friendship_status"], "friends")
        self.assertEqual(header["visibility"]["stats"], "public")
        self.assertEqual(header["friend_count"], 1)
        self.assertIsNotNone(header["stats"])
        self.assertIsNotNone(header["currently_reading"])

    def test_token_friend_on_friends_only_library(self) -> None:
        self.bookmark(self.novel, note="token note")
        NovelRating.objects.create(novel=self.novel, user=self.owner, rating=4)
        self.set_privacy(
            library="friends", library_notes="friends", library_ratings="friends"
        )
        library_url = "/users/profile/profowner/library/"
        token_body = payload(self._token_get(library_url, self.friend))
        self.assertEqual(token_body["results"][0]["note"], "token note")
        self.assertEqual(token_body["results"][0]["user_rating"], 4)
        # Token and session payloads are identical, key order included.
        session_body = payload(self.get_as(library_url, self.friend))
        assert_same_json(self, token_body, session_body)

    def test_token_owner_on_header_and_friends_only_library(self) -> None:
        self.bookmark(self.novel)
        self.add_history()
        # Default privacy is private everywhere; the owner still passes.
        self.set_privacy(library="friends")
        header = payload(self._token_get("/users/profile/profowner/", self.owner))
        self.assertEqual(header["friendship_status"], "self")
        self.assertEqual(header["friend_count"], 1)
        self.assertIsNotNone(header["stats"])
        self.assertIsNotNone(header["currently_reading"])
        response = self._token_get("/users/profile/profowner/library/", self.owner)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["count"], 1)

    def test_valid_token_stranger_still_denied_friends_only_tab(self) -> None:
        self.set_privacy(library="friends")
        response = self._token_get("/users/profile/profowner/library/", self.stranger)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            payload(response),
            {
                "detail": "This user's library is private.",
                "code": "permission_denied",
            },
        )


# --- RICH FIXTURE START ---
def _rich_uuid(number: int) -> UUID:
    return UUID(int=number)


_RICH_BASE = datetime(2024, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)


def build_rich_profile_fixture() -> dict[str, Any]:
    """One rich profile with pinned ids and timestamps throughout.

    Every id a payload can carry is pinned and every timestamp a
    payload can carry is overwritten with a fixed value after
    creation, so the payloads are byte-stable across runs and can be
    compared, key order included, against the frozen published payloads in
    ``RICH_EXPECTED`` (captured from the published API at
    ``c36645f3^``). The data exercises the nested shapes the sparse
    characterization tests leave null or empty: a suggested source
    with authors, tags and a latest chapter, both histories (the
    friend's finished chapter opens a ``reading_history.resume`` on
    the header's novel cards; the library mirror carries no
    progress), folder/note/rating on the library bookmark, keyed review
    reactions, a voted comment tree with a chapter target, and a
    reading list with a collaborator and a noted first item.
    """
    cache.clear()
    base = _RICH_BASE
    public = {section: "public" for section in PRIVACY_SECTIONS}
    owner = CustomUser.objects.create_user(
        username="richowner",
        email="richowner@example.com",
        password="pw12345!",
        id=_rich_uuid(1),
        bio="Rich bio",
        social_links={"mal": "richmal", "website": "https://example.com"},
        privacy_settings=public,
    )
    friend = CustomUser.objects.create_user(
        username="richfriend",
        email="richfriend@example.com",
        password="pw12345!",
        id=_rich_uuid(2),
        show_r18="blur",
    )
    buddy = CustomUser.objects.create_user(
        username="richbuddy",
        email="richbuddy@example.com",
        password="pw12345!",
        id=_rich_uuid(3),
    )
    for user, joined in (
        (owner, base - timedelta(days=365)),
        (friend, base - timedelta(days=364)),
        (buddy, base - timedelta(days=363)),
    ):
        CustomUser.objects.filter(pk=user.pk).update(date_joined=joined)

    novel = Novel.objects.create(
        id=_rich_uuid(2001), slug="rich-alpha", novel_path="rich-alpha"
    )
    Novel.objects.filter(pk=novel.pk).update(created_at=base)
    external = ExternalSource.objects.create(id=3001, source_name="rich-alpha-site")
    source = make_source(
        novel,
        external=external,
        title="Rich Alpha",
        source_url="http://rich-alpha.example/novel/1",
        source_slug="rich-alpha-en",
        status="Ongoing",
        synopsis="Rich alpha synopsis.",
        edition="Web Novel",
        id=4001,
    )
    chapters = {
        number: Chapter.objects.create(
            id=5000 + number,
            novel_from_source=source,
            chapter_id=number,
            url=f"http://rich-alpha.example/novel/{number}",
            title=f"Rich Chapter {number}",
            has_content=True,
        )
        for number in (1, 2, 3)
    }
    source.latest_available_chapter = chapters[3]
    source.chapters_count = 3
    source.available_chapters_count = 3
    source.last_chapter_update = base + timedelta(days=1)
    source.save(
        update_fields=[
            "latest_available_chapter",
            "chapters_count",
            "available_chapters_count",
            "last_chapter_update",
        ]
    )
    NovelFromSource.objects.filter(pk=source.pk).update(
        created_at=base, updated_at=base
    )
    author = Author.objects.create(id=6001, name="Rich Author")
    action = Tag.objects.create(id=6002, name="Action")
    drama = Tag.objects.create(id=6003, name="Drama")
    source.authors.add(author)
    source.tags.add(action, drama)
    source.genres.add(action)

    folder = LibraryFolder.objects.create(
        id=_rich_uuid(7001), user=owner, name="Rich folder", position=0
    )
    NovelBookmark.objects.create(
        id=_rich_uuid(7002),
        user=owner,
        novel=novel,
        folder=folder,
        note="rich owner note",
        position=0,
    )
    NovelBookmark.objects.create(
        id=_rich_uuid(7003), user=friend, novel=novel, position=0
    )
    NovelRating.objects.create(novel=novel, user=owner, rating=4)
    NovelRating.objects.create(novel=novel, user=friend, rating=5)

    owner_history = ReadingHistory.objects.create(
        id=_rich_uuid(8001),
        user=owner,
        novel=novel,
        source=source,
        current_chapter=chapters[2],
        position=0.5,
    )
    ReadingHistory.objects.filter(pk=owner_history.pk).update(
        last_read_at=base + timedelta(days=2)
    )
    friend_history = ReadingHistory.objects.create(
        id=_rich_uuid(8002),
        user=friend,
        novel=novel,
        source=source,
        current_chapter=chapters[1],
        position=0.96,
    )
    ReadingHistory.objects.filter(pk=friend_history.pk).update(
        last_read_at=base + timedelta(days=1)
    )
    ProfilePinnedNovel.objects.create(
        id=_rich_uuid(9001), user=owner, novel=novel, position=0
    )

    review = Review.objects.create(
        id=_rich_uuid(10001),
        novel=novel,
        user=owner,
        title="Rich review",
        content="Rich review body",
        rating=5,
    )
    Review.objects.filter(pk=review.pk).update(
        created_at=base + timedelta(days=3),
        updated_at=base + timedelta(days=3, hours=2),
    )
    heart = ReviewReaction.objects.create(
        id=_rich_uuid(11001),
        review=review,
        ip_address="127.0.0.1",
        reaction="heart",
    )
    ReviewReaction.objects.filter(pk=heart.pk).update(
        created_at=base + timedelta(days=3, hours=1)
    )
    laugh = ReviewReaction.objects.create(
        id=_rich_uuid(11002),
        review=review,
        user=friend,
        ip_address="127.0.0.1",
        reaction="laugh",
    )
    ReviewReaction.objects.filter(pk=laugh.pk).update(
        created_at=base + timedelta(days=3, hours=2)
    )

    novel_root = Comment.objects.create(
        id=_rich_uuid(12001),
        user=owner,
        author_name="richowner",
        novel=novel,
        message="rich novel root",
        upvotes=2,
        downvotes=1,
    )
    Comment.objects.filter(pk=novel_root.pk).update(created_at=base + timedelta(days=4))
    reply = Comment.objects.create(
        id=_rich_uuid(12002),
        user=buddy,
        author_name="richbuddy",
        novel=novel,
        parent=novel_root,
        message="rich reply",
    )
    Comment.objects.filter(pk=reply.pk).update(
        created_at=base + timedelta(days=4, hours=1)
    )
    chapter_root = Comment.objects.create(
        id=_rich_uuid(12003),
        user=owner,
        author_name="richowner",
        chapter=chapters[1],
        message="rich chapter root",
    )
    Comment.objects.filter(pk=chapter_root.pk).update(
        created_at=base + timedelta(days=5)
    )
    CommentVote.objects.create(comment=novel_root, user=friend, vote_type="up")
    CommentVote.objects.create(comment=reply, user=friend, vote_type="down")

    reading_list = ReadingList.objects.create(
        id=_rich_uuid(13001),
        user=owner,
        title="Rich List",
        description="Rich description",
        is_public=True,
    )
    ReadingList.objects.filter(pk=reading_list.pk).update(
        created_at=base + timedelta(days=6),
        updated_at=base + timedelta(days=7),
    )
    item = ReadingListItem.objects.create(
        id=_rich_uuid(13002),
        reading_list=reading_list,
        novel=novel,
        note="First pick",
        position=0,
    )
    ReadingListItem.objects.filter(pk=item.pk).update(
        added_at=base + timedelta(days=6, hours=1)
    )
    collaborator = ReadingListCollaborator.objects.create(
        id=_rich_uuid(13003),
        reading_list=reading_list,
        user=friend,
        role=ReadingListCollaborator.EDITOR,
    )
    ReadingListCollaborator.objects.filter(pk=collaborator.pk).update(
        created_at=base + timedelta(days=6, hours=2)
    )

    Friendship.objects.create(
        id=_rich_uuid(14001),
        requester=owner,
        addressee=friend,
        status=Friendship.ACCEPTED,
    )
    Friendship.objects.create(
        id=_rich_uuid(14002),
        requester=buddy,
        addressee=owner,
        status=Friendship.ACCEPTED,
    )
    return {"owner": owner, "friend": friend, "buddy": buddy, "novel": novel}


# --- RICH FIXTURE END ---

# Frozen published payloads for the rich fixture above, captured from the
# implementation before the port (c36645f3^) for the anonymous and the
# authenticated (friend) viewer, keyed by operation. Pinned ids and
# timestamps in the fixture make them byte-stable across runs (the
# capture was run twice and the two files were identical).
RICH_EXPECTED: dict[str, Any] = json.loads(r"""{
 "anonymous": {
  "header": {
   "id": 1,
   "username": "richowner",
   "profile_pic": null,
   "banner": null,
   "bio": "Rich bio",
   "date_joined": "2023-01-02T03:04:05.123456Z",
   "social_links": {
    "mal": "richmal",
    "website": "https://example.com"
   },
   "friendship_status": "none",
   "friendship_id": null,
   "friend_count": 2,
   "visibility": {
    "library": "public",
    "library_notes": "public",
    "library_ratings": "public",
    "reading_lists": "public",
    "reviews": "public",
    "comments": "public",
    "stats": "public",
    "reading_history": "public",
    "friends": "public"
   },
   "pinned_novels": [
    {
     "id": "00000000-0000-0000-0000-0000000007d1",
     "slug": "rich-alpha",
     "avg_rating": 4.5,
     "rating_count": 2,
     "total_views": 0,
     "weekly_views": 0,
     "suggested_source": {
      "id": 4001,
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "authors": [
       "Rich Author"
      ],
      "tags": [
       "Action",
       "Drama"
      ],
      "chapters_count": 3,
      "available_chapters_count": 3,
      "last_chapter_update": "2024-01-03T03:04:05.123456Z",
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false,
      "edition": "Web Novel"
     },
     "languages": [
      "en"
     ],
     "is_adult": false,
     "is_bookmarked": null,
     "comment_count": 0,
     "reading_history": null,
     "reading_source": null,
     "is_dmca": false,
     "created_at": "2024-01-02T03:04:05.123456Z"
    }
   ],
   "stats": {
    "chapters_read_count": 2,
    "chapters_not_read_yet_count": 1,
    "novels_count": 1
   },
   "currently_reading": {
    "novel": {
     "id": "00000000-0000-0000-0000-0000000007d1",
     "slug": "rich-alpha",
     "avg_rating": 4.5,
     "rating_count": 2,
     "total_views": 0,
     "weekly_views": 0,
     "suggested_source": {
      "id": 4001,
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "authors": [
       "Rich Author"
      ],
      "tags": [
       "Action",
       "Drama"
      ],
      "chapters_count": 3,
      "available_chapters_count": 3,
      "last_chapter_update": "2024-01-03T03:04:05.123456Z",
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false,
      "edition": "Web Novel"
     },
     "languages": [
      "en"
     ],
     "is_adult": false,
     "is_bookmarked": null,
     "comment_count": 0,
     "reading_history": null,
     "reading_source": null,
     "is_dmca": false,
     "created_at": "2024-01-02T03:04:05.123456Z"
    },
    "last_read_at": "2024-01-04T03:04:05.123456Z",
    "current_chapter": 2,
    "position": 0.5,
    "source_slug": "rich-alpha-en"
   },
   "top_genres": [
    {
     "name": "Action",
     "count": 1
    },
    {
     "name": "Drama",
     "count": 1
    }
   ],
   "recent_reads": [
    {
     "novel": {
      "id": "00000000-0000-0000-0000-0000000007d1",
      "slug": "rich-alpha",
      "avg_rating": 4.5,
      "rating_count": 2,
      "total_views": 0,
      "weekly_views": 0,
      "suggested_source": {
       "id": 4001,
       "title": "Rich Alpha",
       "source_slug": "rich-alpha-en",
       "novel_slug": "rich-alpha",
       "novel_id": "00000000-0000-0000-0000-0000000007d1",
       "cover_min_url": null,
       "authors": [
        "Rich Author"
       ],
       "tags": [
        "Action",
        "Drama"
       ],
       "chapters_count": 3,
       "available_chapters_count": 3,
       "last_chapter_update": "2024-01-03T03:04:05.123456Z",
       "latest_available_chapter": {
        "id": 5003,
        "chapter_id": 3,
        "number": 3,
        "title": "Rich Chapter 3",
        "display_title": "Rich Chapter 3",
        "url": "http://rich-alpha.example/novel/3",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       },
       "is_adult": false,
       "edition": "Web Novel"
      },
      "languages": [
       "en"
      ],
      "is_adult": false,
      "is_bookmarked": null,
      "comment_count": 0,
      "reading_history": null,
      "reading_source": null,
      "is_dmca": false,
      "created_at": "2024-01-02T03:04:05.123456Z"
     },
     "last_read_at": "2024-01-04T03:04:05.123456Z",
     "current_chapter": 2,
     "position": 0.5
    }
   ]
  },
  "library": {
   "folders": [
    {
     "id": "00000000-0000-0000-0000-000000001b59",
     "name": "Rich folder",
     "count": 1
    }
   ],
   "sort": "custom",
   "count": 1,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-0000000007d1",
     "slug": "rich-alpha",
     "is_adult": false,
     "is_dmca": false,
     "is_bookmarked": false,
     "bookmark_id": "00000000-0000-0000-0000-000000001b5a",
     "note": "rich owner note",
     "folder": "00000000-0000-0000-0000-000000001b59",
     "folder_name": "Rich folder",
     "user_rating": 4,
     "suggested_source": {
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "available_chapters_count": 3,
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false
     },
     "reading_source": null,
     "reading_history": null
    }
   ]
  },
  "reviews": {
   "count": 1,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-000000002711",
     "novel_title": "Rich Alpha",
     "novel_slug": "rich-alpha",
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "title": "Rich review",
     "content": "Rich review body",
     "rating": 5,
     "created_at": "2024-01-05T03:04:05.123456Z",
     "updated_at": "2024-01-05T05:04:05.123456Z",
     "reaction_count": 2,
     "reactions": [
      {
       "id": "00000000-0000-0000-0000-000000002afa",
       "reaction": "laugh"
      },
      {
       "id": "00000000-0000-0000-0000-000000002af9",
       "reaction": "heart"
      }
     ],
     "current_user_reaction": {
      "id": "00000000-0000-0000-0000-000000002af9",
      "reaction": "heart"
     }
    }
   ]
  },
  "comments": {
   "count": 2,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-000000002ee3",
     "author_name": "richowner",
     "message": "rich chapter root",
     "contains_spoiler": false,
     "created_at": "2024-01-07T03:04:05.123456Z",
     "upvotes": 0,
     "downvotes": 0,
     "vote_score": 0,
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "replies": [],
     "user_vote": null,
     "target_type": "chapter",
     "target_title": "Rich Chapter 1",
     "target_slug": null,
     "target_novel_slug": "rich-alpha",
     "target_source_slug": "rich-alpha-en",
     "target_chapter_number": 1
    },
    {
     "id": "00000000-0000-0000-0000-000000002ee1",
     "author_name": "richowner",
     "message": "rich novel root",
     "contains_spoiler": false,
     "created_at": "2024-01-06T03:04:05.123456Z",
     "upvotes": 3,
     "downvotes": 1,
     "vote_score": 2,
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "replies": [
      {
       "id": "00000000-0000-0000-0000-000000002ee2",
       "author_name": "richbuddy",
       "message": "rich reply",
       "contains_spoiler": false,
       "created_at": "2024-01-06T04:04:05.123456Z",
       "upvotes": 0,
       "downvotes": 1,
       "vote_score": -1,
       "user": {
        "id": 3,
        "username": "richbuddy",
        "profile_pic": null
       },
       "replies": [],
       "user_vote": null,
       "target_type": "novel",
       "target_title": "Rich Alpha",
       "target_slug": "rich-alpha",
       "target_novel_slug": "rich-alpha",
       "target_source_slug": null,
       "target_chapter_number": null
      }
     ],
     "user_vote": null,
     "target_type": "novel",
     "target_title": "Rich Alpha",
     "target_slug": "rich-alpha",
     "target_novel_slug": "rich-alpha",
     "target_source_slug": null,
     "target_chapter_number": null
    }
   ]
  },
  "reading_lists": {
   "count": 1,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-0000000032c9",
     "title": "Rich List",
     "description": "Rich description",
     "is_public": true,
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "user_role": null,
     "collaborators": [
      {
       "id": "00000000-0000-0000-0000-0000000032cb",
       "user": {
        "id": 2,
        "username": "richfriend",
        "profile_pic": null
       },
       "role": "editor",
       "created_at": "2024-01-08T05:04:05.123456Z"
      }
     ],
     "items_count": 1,
     "created_at": "2024-01-08T03:04:05.123456Z",
     "updated_at": "2024-01-09T03:04:05.123456Z",
     "first_item": {
      "id": "00000000-0000-0000-0000-0000000032ca",
      "novel": {
       "id": "00000000-0000-0000-0000-0000000007d1",
       "suggested_source": {
        "id": 4001,
        "title": "Rich Alpha",
        "cover_min_url": null
       },
       "is_adult": false
      },
      "note": "First pick",
      "position": 0,
      "added_at": "2024-01-08T04:04:05.123456Z"
     },
     "items_ids": [
      "00000000-0000-0000-0000-0000000007d1"
     ]
    }
   ]
  },
  "friends": {
   "count": 2,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": 3,
     "username": "richbuddy",
     "profile_pic": null
    },
    {
     "id": 2,
     "username": "richfriend",
     "profile_pic": null
    }
   ]
  }
 },
 "authenticated": {
  "header": {
   "id": 1,
   "username": "richowner",
   "profile_pic": null,
   "banner": null,
   "bio": "Rich bio",
   "date_joined": "2023-01-02T03:04:05.123456Z",
   "social_links": {
    "mal": "richmal",
    "website": "https://example.com"
   },
   "friendship_status": "friends",
   "friendship_id": null,
   "friend_count": 2,
   "visibility": {
    "library": "public",
    "library_notes": "public",
    "library_ratings": "public",
    "reading_lists": "public",
    "reviews": "public",
    "comments": "public",
    "stats": "public",
    "reading_history": "public",
    "friends": "public"
   },
   "pinned_novels": [
    {
     "id": "00000000-0000-0000-0000-0000000007d1",
     "slug": "rich-alpha",
     "avg_rating": 4.5,
     "rating_count": 2,
     "total_views": 0,
     "weekly_views": 0,
     "suggested_source": {
      "id": 4001,
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "authors": [
       "Rich Author"
      ],
      "tags": [
       "Action",
       "Drama"
      ],
      "chapters_count": 3,
      "available_chapters_count": 3,
      "last_chapter_update": "2024-01-03T03:04:05.123456Z",
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false,
      "edition": "Web Novel"
     },
     "languages": [
      "en"
     ],
     "is_adult": false,
     "is_bookmarked": true,
     "comment_count": 0,
     "reading_history": {
      "id": "00000000-0000-0000-0000-000000001f42",
      "novel_slug": "rich-alpha",
      "source_slug": "rich-alpha-en",
      "source_name": "rich-alpha-site",
      "current_chapter": {
       "id": 5001,
       "chapter_id": 1,
       "number": 1,
       "title": "Rich Chapter 1",
       "display_title": "Rich Chapter 1",
       "url": "http://rich-alpha.example/novel/1",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "position": 0.96,
      "last_read_at": "2024-01-03T03:04:05.123456Z",
      "resume": {
       "chapter": {
        "id": 5002,
        "chapter_id": 2,
        "number": 2,
        "title": "Rich Chapter 2",
        "display_title": "Rich Chapter 2",
        "url": "http://rich-alpha.example/novel/2",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       },
       "progress": 0
      },
      "unread_chapters": 2,
      "source_latest_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      }
     },
     "reading_source": {
      "id": 4001,
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "authors": [
       "Rich Author"
      ],
      "tags": [
       "Action",
       "Drama"
      ],
      "chapters_count": 3,
      "available_chapters_count": 3,
      "last_chapter_update": "2024-01-03T03:04:05.123456Z",
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false,
      "edition": "Web Novel"
     },
     "is_dmca": false,
     "created_at": "2024-01-02T03:04:05.123456Z"
    }
   ],
   "stats": {
    "chapters_read_count": 2,
    "chapters_not_read_yet_count": 1,
    "novels_count": 1
   },
   "currently_reading": {
    "novel": {
     "id": "00000000-0000-0000-0000-0000000007d1",
     "slug": "rich-alpha",
     "avg_rating": 4.5,
     "rating_count": 2,
     "total_views": 0,
     "weekly_views": 0,
     "suggested_source": {
      "id": 4001,
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "authors": [
       "Rich Author"
      ],
      "tags": [
       "Action",
       "Drama"
      ],
      "chapters_count": 3,
      "available_chapters_count": 3,
      "last_chapter_update": "2024-01-03T03:04:05.123456Z",
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false,
      "edition": "Web Novel"
     },
     "languages": [
      "en"
     ],
     "is_adult": false,
     "is_bookmarked": true,
     "comment_count": 0,
     "reading_history": {
      "id": "00000000-0000-0000-0000-000000001f42",
      "novel_slug": "rich-alpha",
      "source_slug": "rich-alpha-en",
      "source_name": "rich-alpha-site",
      "current_chapter": {
       "id": 5001,
       "chapter_id": 1,
       "number": 1,
       "title": "Rich Chapter 1",
       "display_title": "Rich Chapter 1",
       "url": "http://rich-alpha.example/novel/1",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "position": 0.96,
      "last_read_at": "2024-01-03T03:04:05.123456Z",
      "resume": {
       "chapter": {
        "id": 5002,
        "chapter_id": 2,
        "number": 2,
        "title": "Rich Chapter 2",
        "display_title": "Rich Chapter 2",
        "url": "http://rich-alpha.example/novel/2",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       },
       "progress": 0
      },
      "unread_chapters": 2,
      "source_latest_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      }
     },
     "reading_source": {
      "id": 4001,
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "authors": [
       "Rich Author"
      ],
      "tags": [
       "Action",
       "Drama"
      ],
      "chapters_count": 3,
      "available_chapters_count": 3,
      "last_chapter_update": "2024-01-03T03:04:05.123456Z",
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false,
      "edition": "Web Novel"
     },
     "is_dmca": false,
     "created_at": "2024-01-02T03:04:05.123456Z"
    },
    "last_read_at": "2024-01-04T03:04:05.123456Z",
    "current_chapter": 2,
    "position": 0.5,
    "source_slug": "rich-alpha-en"
   },
   "top_genres": [
    {
     "name": "Action",
     "count": 1
    },
    {
     "name": "Drama",
     "count": 1
    }
   ],
   "recent_reads": [
    {
     "novel": {
      "id": "00000000-0000-0000-0000-0000000007d1",
      "slug": "rich-alpha",
      "avg_rating": 4.5,
      "rating_count": 2,
      "total_views": 0,
      "weekly_views": 0,
      "suggested_source": {
       "id": 4001,
       "title": "Rich Alpha",
       "source_slug": "rich-alpha-en",
       "novel_slug": "rich-alpha",
       "novel_id": "00000000-0000-0000-0000-0000000007d1",
       "cover_min_url": null,
       "authors": [
        "Rich Author"
       ],
       "tags": [
        "Action",
        "Drama"
       ],
       "chapters_count": 3,
       "available_chapters_count": 3,
       "last_chapter_update": "2024-01-03T03:04:05.123456Z",
       "latest_available_chapter": {
        "id": 5003,
        "chapter_id": 3,
        "number": 3,
        "title": "Rich Chapter 3",
        "display_title": "Rich Chapter 3",
        "url": "http://rich-alpha.example/novel/3",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       },
       "is_adult": false,
       "edition": "Web Novel"
      },
      "languages": [
       "en"
      ],
      "is_adult": false,
      "is_bookmarked": true,
      "comment_count": 0,
      "reading_history": {
       "id": "00000000-0000-0000-0000-000000001f42",
       "novel_slug": "rich-alpha",
       "source_slug": "rich-alpha-en",
       "source_name": "rich-alpha-site",
       "current_chapter": {
        "id": 5001,
        "chapter_id": 1,
        "number": 1,
        "title": "Rich Chapter 1",
        "display_title": "Rich Chapter 1",
        "url": "http://rich-alpha.example/novel/1",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       },
       "position": 0.96,
       "last_read_at": "2024-01-03T03:04:05.123456Z",
       "resume": {
        "chapter": {
         "id": 5002,
         "chapter_id": 2,
         "number": 2,
         "title": "Rich Chapter 2",
         "display_title": "Rich Chapter 2",
         "url": "http://rich-alpha.example/novel/2",
         "volume": 0,
         "volume_title": null,
         "has_content": true
        },
        "progress": 0
       },
       "unread_chapters": 2,
       "source_latest_chapter": {
        "id": 5003,
        "chapter_id": 3,
        "number": 3,
        "title": "Rich Chapter 3",
        "display_title": "Rich Chapter 3",
        "url": "http://rich-alpha.example/novel/3",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       }
      },
      "reading_source": {
       "id": 4001,
       "title": "Rich Alpha",
       "source_slug": "rich-alpha-en",
       "novel_slug": "rich-alpha",
       "novel_id": "00000000-0000-0000-0000-0000000007d1",
       "cover_min_url": null,
       "authors": [
        "Rich Author"
       ],
       "tags": [
        "Action",
        "Drama"
       ],
       "chapters_count": 3,
       "available_chapters_count": 3,
       "last_chapter_update": "2024-01-03T03:04:05.123456Z",
       "latest_available_chapter": {
        "id": 5003,
        "chapter_id": 3,
        "number": 3,
        "title": "Rich Chapter 3",
        "display_title": "Rich Chapter 3",
        "url": "http://rich-alpha.example/novel/3",
        "volume": 0,
        "volume_title": null,
        "has_content": true
       },
       "is_adult": false,
       "edition": "Web Novel"
      },
      "is_dmca": false,
      "created_at": "2024-01-02T03:04:05.123456Z"
     },
     "last_read_at": "2024-01-04T03:04:05.123456Z",
     "current_chapter": 2,
     "position": 0.5
    }
   ]
  },
  "library": {
   "folders": [
    {
     "id": "00000000-0000-0000-0000-000000001b59",
     "name": "Rich folder",
     "count": 1
    }
   ],
   "sort": "custom",
   "count": 1,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-0000000007d1",
     "slug": "rich-alpha",
     "is_adult": false,
     "is_dmca": false,
     "is_bookmarked": true,
     "bookmark_id": "00000000-0000-0000-0000-000000001b5a",
     "note": "rich owner note",
     "folder": "00000000-0000-0000-0000-000000001b59",
     "folder_name": "Rich folder",
     "user_rating": 4,
     "suggested_source": {
      "title": "Rich Alpha",
      "source_slug": "rich-alpha-en",
      "novel_slug": "rich-alpha",
      "novel_id": "00000000-0000-0000-0000-0000000007d1",
      "cover_min_url": null,
      "available_chapters_count": 3,
      "latest_available_chapter": {
       "id": 5003,
       "chapter_id": 3,
       "number": 3,
       "title": "Rich Chapter 3",
       "display_title": "Rich Chapter 3",
       "url": "http://rich-alpha.example/novel/3",
       "volume": 0,
       "volume_title": null,
       "has_content": true
      },
      "is_adult": false
     },
     "reading_source": null,
     "reading_history": null
    }
   ]
  },
  "reviews": {
   "count": 1,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-000000002711",
     "novel_title": "Rich Alpha",
     "novel_slug": "rich-alpha",
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "title": "Rich review",
     "content": "Rich review body",
     "rating": 5,
     "created_at": "2024-01-05T03:04:05.123456Z",
     "updated_at": "2024-01-05T05:04:05.123456Z",
     "reaction_count": 2,
     "reactions": [
      {
       "id": "00000000-0000-0000-0000-000000002afa",
       "reaction": "laugh"
      },
      {
       "id": "00000000-0000-0000-0000-000000002af9",
       "reaction": "heart"
      }
     ],
     "current_user_reaction": {
      "id": "00000000-0000-0000-0000-000000002afa",
      "reaction": "laugh"
     }
    }
   ]
  },
  "comments": {
   "count": 2,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-000000002ee3",
     "author_name": "richowner",
     "message": "rich chapter root",
     "contains_spoiler": false,
     "created_at": "2024-01-07T03:04:05.123456Z",
     "upvotes": 0,
     "downvotes": 0,
     "vote_score": 0,
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "replies": [],
     "user_vote": null,
     "target_type": "chapter",
     "target_title": "Rich Chapter 1",
     "target_slug": null,
     "target_novel_slug": "rich-alpha",
     "target_source_slug": "rich-alpha-en",
     "target_chapter_number": 1
    },
    {
     "id": "00000000-0000-0000-0000-000000002ee1",
     "author_name": "richowner",
     "message": "rich novel root",
     "contains_spoiler": false,
     "created_at": "2024-01-06T03:04:05.123456Z",
     "upvotes": 3,
     "downvotes": 1,
     "vote_score": 2,
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "replies": [
      {
       "id": "00000000-0000-0000-0000-000000002ee2",
       "author_name": "richbuddy",
       "message": "rich reply",
       "contains_spoiler": false,
       "created_at": "2024-01-06T04:04:05.123456Z",
       "upvotes": 0,
       "downvotes": 1,
       "vote_score": -1,
       "user": {
        "id": 3,
        "username": "richbuddy",
        "profile_pic": null
       },
       "replies": [],
       "user_vote": "down",
       "target_type": "novel",
       "target_title": "Rich Alpha",
       "target_slug": "rich-alpha",
       "target_novel_slug": "rich-alpha",
       "target_source_slug": null,
       "target_chapter_number": null
      }
     ],
     "user_vote": "up",
     "target_type": "novel",
     "target_title": "Rich Alpha",
     "target_slug": "rich-alpha",
     "target_novel_slug": "rich-alpha",
     "target_source_slug": null,
     "target_chapter_number": null
    }
   ]
  },
  "reading_lists": {
   "count": 1,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": "00000000-0000-0000-0000-0000000032c9",
     "title": "Rich List",
     "description": "Rich description",
     "is_public": true,
     "user": {
      "id": 1,
      "username": "richowner",
      "profile_pic": null
     },
     "user_role": "editor",
     "collaborators": [
      {
       "id": "00000000-0000-0000-0000-0000000032cb",
       "user": {
        "id": 2,
        "username": "richfriend",
        "profile_pic": null
       },
       "role": "editor",
       "created_at": "2024-01-08T05:04:05.123456Z"
      }
     ],
     "items_count": 1,
     "created_at": "2024-01-08T03:04:05.123456Z",
     "updated_at": "2024-01-09T03:04:05.123456Z",
     "first_item": {
      "id": "00000000-0000-0000-0000-0000000032ca",
      "novel": {
       "id": "00000000-0000-0000-0000-0000000007d1",
       "suggested_source": {
        "id": 4001,
        "title": "Rich Alpha",
        "cover_min_url": null
       },
       "is_adult": false
      },
      "note": "First pick",
      "position": 0,
      "added_at": "2024-01-08T04:04:05.123456Z"
     },
     "items_ids": [
      "00000000-0000-0000-0000-0000000007d1"
     ]
    }
   ]
  },
  "friends": {
   "count": 2,
   "next": null,
   "previous": null,
   "total_pages": 1,
   "results": [
    {
     "id": 3,
     "username": "richbuddy",
     "profile_pic": null
    },
    {
     "id": 2,
     "username": "richfriend",
     "profile_pic": null
    }
   ]
  }
 }
}""")

_RICH_OPS: dict[str, tuple[str, dict[str, Any]]] = {
    "header": ("/users/profile/richowner/", {}),
    "library": (
        "/users/profile/richowner/library/",
        {"page": 1, "page_size": 24, "folder": "all", "sort": "custom"},
    ),
    "reviews": ("/users/profile/richowner/reviews/", {"page": 1, "page_size": 20}),
    "comments": ("/users/profile/richowner/comments/", {"page": 1, "page_size": 20}),
    "reading_lists": (
        "/users/profile/richowner/reading-lists/",
        {"page": 1, "page_size": 20},
    ),
    "friends": ("/users/profile/richowner/friends/", {"page_size": 100}),
}


class FrozenRichPayloadTests(TestCase):
    """Depth>=2 key order and values against the frozen published payloads.

    ``assert_same_json`` recurses into every nested object, so a key
    reordering or a dropped/added key at any level (header stats,
    suggested source and its latest chapter, the reading-history
    resume, review reactions, comment replies and targets, the
    reading-list first item and collaborators) fails with its JSON
    path, for the anonymous and the authenticated viewer alike.
    """

    def setUp(self) -> None:
        fixture = build_rich_profile_fixture()
        self.friend: CustomUser = fixture["friend"]

    def test_rich_payloads_match_frozen_snapshot(self) -> None:
        viewers: list[tuple[str, CustomUser | None]] = [
            ("anonymous", None),
            ("authenticated", self.friend),
        ]
        for viewer_name, viewer in viewers:
            if viewer is None:
                self.client.logout()
            else:
                self.client.force_login(viewer)
            for operation, (url, params) in _RICH_OPS.items():
                with self.subTest(viewer=viewer_name, operation=operation):
                    response = self.client.get(url, params)
                    self.assertEqual(response.status_code, 200, payload(response))
                    expected = RICH_EXPECTED[viewer_name][operation]
                    assert_same_json(self, payload(response), expected)

    def test_rich_fixture_really_exercises_the_nested_shapes(self) -> None:
        # Guard against the frozen payloads silently degenerating to
        # nulls/empties: the shapes this class exists to pin are present.
        self.client.force_login(self.friend)
        header = payload(self.client.get("/users/profile/richowner/"))
        pinned_source = header["pinned_novels"][0]["suggested_source"]
        self.assertIsNotNone(pinned_source["latest_available_chapter"])
        self.assertEqual(pinned_source["authors"], ["Rich Author"])
        self.assertEqual(pinned_source["tags"], ["Action", "Drama"])
        self.assertIsNotNone(header["currently_reading"]["novel"]["suggested_source"])
        # The friend viewer carries a resume on the header cards ...
        resume = header["pinned_novels"][0]["reading_history"]["resume"]
        self.assertEqual(resume["chapter"]["chapter_id"], 2)
        # ... but the profile library mirror never carries progress.
        library = payload(self.client.get("/users/profile/richowner/library/"))
        self.assertIsNone(library["results"][0]["reading_history"])
        reviews = payload(self.client.get("/users/profile/richowner/reviews/"))
        self.assertEqual(reviews["results"][0]["reaction_count"], 2)
        self.assertEqual(
            reviews["results"][0]["current_user_reaction"]["reaction"], "laugh"
        )
