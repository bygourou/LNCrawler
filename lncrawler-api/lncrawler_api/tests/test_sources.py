"""Sources/chapters endpoints: characterization shared by the DRF and Ninja stacks.

Literal URLs (no ``reverse``) so the same tests pin both implementations:
source detail (languages query, viewer-aware nested novel), chapter content
(content/unavailable profiles), chapters list (``around``/search), gallery
and the IP-keyed source vote.
"""

import json
import os
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from rest_framework.authtoken.models import Token

from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    NovelAlias,
    NovelRating,
    SourceVote,
)
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.models.users_models import NovelBookmark, ReadingHistory
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.tests.helpers import MergeTestCase, make_novel, payload

SOURCE_DETAIL_KEYS = [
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
    "novel",
]
NOVEL_DETAIL_KEYS = [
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
]
CHAPTER_CARD_KEYS = [
    "id",
    "chapter_id",
    "number",
    "title",
    "display_title",
    "url",
    "volume",
    "volume_title",
    "has_content",
]
CHAPTER_CONTENT_KEYS = [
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
]


class SourceEndpointsTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.novel = make_novel(title="Book", slug="book", novel_path="book")
        self.source = self.make_source(
            self.novel,
            ExternalSource.objects.create(source_name="site"),
            "Book",
            "http://site/book",
            "book",
            "site",
            chapters=3,
        )
        self.source.chapters.update(has_content=True)  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        Chapter.objects.filter(novel_from_source=self.source, chapter_id=2).update(
            has_content=False
        )
        refresh_chapter_stats([self.source.pk])
        self.base = "/novels/book/site"

    def get(self, suffix: str, **params: Any) -> Any:
        return self.client.get(f"{self.base}/{suffix}", params)

    def post_vote_raw(self, raw: bytes) -> Any:
        return self.client.post(
            f"{self.base}/vote/", raw, content_type="application/json"
        )

    def post_vote(self, body: Any) -> Any:
        return self.post_vote_raw(json.dumps(body).encode())

    # -- source detail -----------------------------------------------------

    def test_source_detail_key_order_and_nested_novel(self) -> None:
        response = self.client.get(f"{self.base}/")
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(list(data), SOURCE_DETAIL_KEYS)
        self.assertEqual(list(data["novel"]), NOVEL_DETAIL_KEYS)
        self.assertEqual(list(data["latest_available_chapter"]), CHAPTER_CARD_KEYS)
        self.assertEqual(data["novel"]["slug"], "book")
        self.assertEqual(data["source_name"], "site")
        self.assertIsNone(data["user_vote"])
        self.assertIsNone(data["reading_history"])

    def test_source_detail_languages_frontend_forms(self) -> None:
        # The frontend sends repeated params (explode); comma and blank too.
        for url in [
            f"{self.base}/?languages=en&languages=fr",
            f"{self.base}/?languages=en,fr",
            f"{self.base}/?languages=",
            f"{self.base}/?languages=en%2Cfr",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_source_detail_bad_language_exact_error(self) -> None:
        response = self.client.get(f"{self.base}/?languages=xx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"],
            {"languages": ["Unsupported language: xx."]},
        )

    def test_source_detail_unknown_novel_and_source_404(self) -> None:
        response = self.client.get("/novels/nope/site/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {"detail": "No novel found matching 'nope'.", "code": "not_found"},
        )
        response = self.client.get("/novels/book/nope/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(payload(response)["code"], "not_found")
        # The novel/source lookup runs before the languages validation.
        response = self.client.get("/novels/nope/site/?languages=xx")
        self.assertEqual(response.status_code, 404)

    def test_source_detail_follows_novel_alias_slug(self) -> None:
        NovelAlias.objects.create(slug="old-book", novel=self.novel)
        response = self.client.get("/novels/old-book/site/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["novel"]["slug"], "book")

    def test_source_detail_viewer_vote_rating_bookmark_and_history(self) -> None:
        user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="reader", password="pw12345!"
        )
        NovelRating.objects.create(novel=self.novel, user=user, rating=4)
        NovelBookmark.objects.create(user=user, novel=self.novel)
        chapter1 = Chapter.objects.get(novel_from_source=self.source, chapter_id=1)
        ReadingHistory.objects.create(
            user=user,
            novel=self.novel,
            source=self.source,
            current_chapter=chapter1,
            position=0.25,
        )
        self.post_vote({"vote_type": "up"})

        # Anonymous: the IP-keyed vote shows, the account-bound fields do not.
        data = payload(self.client.get(f"{self.base}/"))
        self.assertEqual(data["user_vote"], "up")
        self.assertIsNone(data["novel"]["user_rating"])
        self.assertFalse(data["novel"]["is_bookmarked"])
        self.assertIsNone(data["reading_history"])
        self.assertIsNone(data["novel"]["reading_history"])

        # Session auth.
        self.client.force_login(user)
        data = payload(self.client.get(f"{self.base}/"))
        self.assertEqual(data["novel"]["user_rating"], 4)
        self.assertTrue(data["novel"]["is_bookmarked"])
        self.assertEqual(
            list(data["reading_history"]),
            [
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
        )
        self.assertEqual(data["reading_history"]["current_chapter"]["chapter_id"], 1)
        self.client.logout()

        # Token auth must see the same viewer fields (request.user is the
        # session user under Ninja, so the router swaps in the token user).
        token = Token.objects.create(user=user)
        data = payload(
            self.client.get(f"{self.base}/", HTTP_AUTHORIZATION=f"Token {token.key}")
        )
        self.assertEqual(data["novel"]["user_rating"], 4)
        self.assertTrue(data["novel"]["is_bookmarked"])
        self.assertIsNotNone(data["reading_history"])

    # -- chapter content ----------------------------------------------------

    def test_chapter_content_key_order_and_neighbours(self) -> None:
        response = self.get("chapter/1/")
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(list(data), CHAPTER_CONTENT_KEYS)
        self.assertTrue(data["body"].startswith("word "))
        self.assertIsNone(data["prev_chapter"])
        self.assertIsNone(data["prev_chapter_id"])
        # Chapter 2 has no content: next *available* is 3, immediate is 2.
        self.assertEqual(data["next_chapter"], 3)
        self.assertEqual(data["next_chapter_id"], 2)
        self.assertEqual(data["next_chapter_number"], 3)
        self.assertEqual(data["comment_count"], 0)
        self.assertIsNone(data["top_comment"])

    def test_chapter_content_top_comment(self) -> None:
        chapter1 = Chapter.objects.get(novel_from_source=self.source, chapter_id=1)
        Comment.objects.create(
            chapter=chapter1,
            author_name="Ana",
            message="Great chapter",
            upvotes=5,
        )
        Comment.objects.create(
            chapter=chapter1,
            author_name="Bob",
            message="secret",
            contains_spoiler=True,
            upvotes=9,
        )
        data = payload(self.get("chapter/1/"))
        self.assertEqual(data["comment_count"], 2)
        self.assertEqual(
            data["top_comment"],
            {
                "id": data["top_comment"]["id"],
                "author_name": "Bob",
                "message": None,
                "contains_spoiler": True,
                "vote_score": 9,
            },
        )
        self.assertEqual(
            list(data["top_comment"]),
            ["id", "author_name", "message", "contains_spoiler", "vote_score"],
        )

    def test_chapter_unavailable_context_exact(self) -> None:
        response = self.get("chapter/2/")
        self.assertEqual(response.status_code, 404)
        body = payload(response)
        self.assertEqual(body["detail"], "Chapter unavailable.")
        self.assertEqual(body["code"], "chapter_unavailable")
        self.assertEqual(
            list(body["context"]),
            [
                "chapter_id",
                "number",
                "title",
                "display_title",
                "novel_title",
                "prev_chapter",
                "next_chapter",
            ],
        )
        self.assertEqual(body["context"]["prev_chapter"], 1)
        self.assertEqual(body["context"]["next_chapter"], 3)
        self.assertEqual(body["context"]["number"], 2)

    def test_chapter_number_float_and_position(self) -> None:
        Chapter.objects.filter(novel_from_source=self.source, chapter_id=3).update(
            number=Decimal("3.50")
        )
        data = payload(self.get("chapter/3/"))
        self.assertEqual(data["number"], 3.5)
        data = payload(self.get("chapter/2/"))
        self.assertEqual(data["context"]["number"], 2)

    def test_chapter_paths_404(self) -> None:
        for suffix in ["chapter/999/", "chapter/abc/", "chapter/-1/", "chapter/0/"]:
            with self.subTest(suffix=suffix):
                response = self.get(suffix)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(payload(response)["code"], "not_found")

    def test_chapter_dmca_451(self) -> None:
        self.novel.is_dmca = True
        self.novel.save(update_fields=["is_dmca"])
        response = self.get("chapter/1/")
        self.assertEqual(response.status_code, 451)
        self.assertEqual(
            payload(response),
            {
                "detail": "This work is unavailable due to a DMCA takedown request.",
                "code": "unavailable_for_legal_reasons",
            },
        )

    # -- chapters list -------------------------------------------------------

    def test_chapters_list_frontend_query_and_key_order(self) -> None:
        # The reader always sends page, page_size and a (possibly blank) search.
        response = self.get("chapters/", page=1, page_size=2, search="")
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(
            list(data),
            [
                "page",
                "novel_id",
                "novel_title",
                "novel_slug",
                "source_id",
                "source_name",
                "source_slug",
                "is_dmca",
                "has_volumes",
                "source_overview_image_url",
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
            ],
        )
        self.assertEqual(list(data["results"][0]), CHAPTER_CARD_KEYS)
        self.assertEqual(data["page"], 1)

    def test_chapters_around_exact_errors(self) -> None:
        cases = {
            "0": "Ensure this value is greater than or equal to 1.",
            "-5": "Ensure this value is greater than or equal to 1.",
            str(
                2**63
            ): "Ensure this value is less than or equal to 9223372036854775807.",
        }
        for raw, message in cases.items():
            with self.subTest(around=raw):
                response = self.client.get(
                    f"{self.base}/chapters/?page_size=2&search=&around={raw}"
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(payload(response)["errors"], {"around": [message]})
        for raw in ["abc", "1.5"]:
            with self.subTest(around=raw[:12]):
                response = self.client.get(
                    f"{self.base}/chapters/?page_size=2&search=&around={raw}"
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    payload(response)["errors"]["around"],
                    ["A valid integer is required."],
                )
        # Past Python's int-string digit cap, DRF reports the oversize string.
        response = self.client.get(
            f"{self.base}/chapters/?page_size=2&around={'9' * 5000}"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"]["around"], ["String value too large."]
        )

    def test_nul_in_query_strings_is_a_400_not_a_500(self) -> None:
        response = self.client.get(f"{self.base}/chapters/?search=%00")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"]["search"],
            ["Null characters are not allowed."],
        )
        response = self.client.get(f"{self.base}/?languages=%00")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"]["languages.0"],
            ["Null characters are not allowed."],
        )

    def test_chapters_search_trimmed_and_repeated_last_wins(self) -> None:
        response = self.client.get(
            f"{self.base}/chapters/?search=%20nope%20&search=%20Chapter%202%20"
        )
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["chapter_id"], 2)

    def test_chapters_around_frontend_form(self) -> None:
        response = self.client.get(
            f"{self.base}/chapters/?page_size=2&search=&around=3"
        )
        data = payload(response)
        self.assertEqual(data["page"], 2)
        self.assertEqual([c["chapter_id"] for c in data["results"]], [3])

    # -- gallery -------------------------------------------------------------

    def test_gallery_key_order_and_frontend_query(self) -> None:
        Chapter.objects.filter(novel_from_source=self.source, chapter_id=1).update(
            images=["a.jpg", "b.jpg"]
        )
        for name in ["a.jpg", "b.jpg"]:
            path = os.path.join(self.tmp, "book", "site", "images", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(b"img")
        response = self.client.get(f"{self.base}/gallery/?page=1&page_size=20")
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(
            list(data),
            [
                "novel_id",
                "novel_title",
                "novel_slug",
                "source_id",
                "source_name",
                "source_slug",
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
            ],
        )
        self.assertEqual(
            list(data["results"][0]),
            ["chapter_id", "chapter_display_title", "image_url", "image_name"],
        )
        self.assertEqual(data["count"], 2)

    def test_gallery_no_images_404_exact(self) -> None:
        response = self.get("gallery/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {"detail": "No images found for this source", "code": "not_found"},
        )

    # -- vote ----------------------------------------------------------------

    def test_vote_switch_and_repeat_semantics(self) -> None:
        response = self.post_vote({"vote_type": "up"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {"upvotes": 1, "downvotes": 0, "vote_score": 1, "user_vote": "up"},
        )
        self.assertEqual(
            list(payload(response)),
            ["upvotes", "downvotes", "vote_score", "user_vote"],
        )
        # Switching moves both counts; repeating the same vote changes nothing.
        self.assertEqual(
            payload(self.post_vote({"vote_type": "down"})),
            {"upvotes": 0, "downvotes": 1, "vote_score": -1, "user_vote": "down"},
        )
        self.assertEqual(
            payload(self.post_vote({"vote_type": "down"})),
            {"upvotes": 0, "downvotes": 1, "vote_score": -1, "user_vote": "down"},
        )

    def test_vote_is_ip_keyed_even_authenticated(self) -> None:
        user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="voter", password="pw12345!"
        )
        self.client.force_login(user)
        self.assertEqual(self.post_vote({"vote_type": "up"}).status_code, 200)
        self.assertEqual(self.source.votes.count(), 1)  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        vote = self.source.votes.first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        assert vote is not None
        self.assertEqual(vote.vote_type, "up")

    def test_vote_create_race_retries_instead_of_500(self) -> None:
        # A concurrent first vote from the same IP wins the unique
        # constraint between the lookup and the insert: the loser must
        # switch the winning row, not surface an IntegrityError.
        self.assertEqual(self.post_vote({"vote_type": "up"}).status_code, 200)
        vote = SourceVote.objects.get(source=self.source)
        manager = MagicMock()
        manager.update_or_create.side_effect = IntegrityError("duplicate")
        manager.get.return_value = vote
        with patch(
            "lncrawler_api.services.sources.SourceVote",
            SimpleNamespace(objects=manager),
        ):
            response = self.post_vote({"vote_type": "down"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {"upvotes": 0, "downvotes": 1, "vote_score": -1, "user_vote": "down"},
        )

    def test_vote_validation_exact_bodies(self) -> None:
        cases: list[tuple[Any, dict[str, Any]]] = [
            ({}, {"vote_type": ["This field is required."]}),
            ({"vote_type": ""}, {"vote_type": ['"" is not a valid choice.']}),
            ({"vote_type": "UP"}, {"vote_type": ['"UP" is not a valid choice.']}),
            ({"vote_type": 123}, {"vote_type": ['"123" is not a valid choice.']}),
            ({"vote_type": True}, {"vote_type": ['"True" is not a valid choice.']}),
            ({"vote_type": None}, {"vote_type": ["This field may not be null."]}),
        ]
        for body, errors in cases:
            with self.subTest(body=body):
                response = self.post_vote(body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(payload(response)["errors"], errors)

    def test_vote_non_object_bodies_exact(self) -> None:
        cases = [
            (b"[]", "Invalid data. Expected a dictionary, but got list."),
            (b'"x"', "Invalid data. Expected a dictionary, but got str."),
            (b"123", "Invalid data. Expected a dictionary, but got int."),
            (b"true", "Invalid data. Expected a dictionary, but got bool."),
            (b"null", "No data provided"),
        ]
        for raw, message in cases:
            with self.subTest(raw=raw):
                response = self.post_vote_raw(raw)
                self.assertEqual(response.status_code, 400)
                # non_field_errors flatten to the detail only (shared handler).
                self.assertEqual(
                    payload(response), {"detail": message, "code": "invalid"}
                )
        # A blank body parses as {} under DRF.
        response = self.post_vote_raw(b"")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"],
            {"vote_type": ["This field is required."]},
        )

    def test_vote_malformed_json_and_nul(self) -> None:
        response = self.post_vote_raw(b"{not json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(payload(response)["code"], "parse_error")
        response = self.post_vote({"vote_type": "\x00"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("vote_type", payload(response)["errors"])

    def test_vote_body_validated_before_404(self) -> None:
        response = self.client.post(
            "/novels/nope/site/vote/",
            json.dumps({"vote_type": "sideways"}).encode(),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        response = self.post_vote({"vote_type": "up"})
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            "/novels/nope/site/vote/",
            json.dumps({"vote_type": "up"}).encode(),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)
