"""Sources/chapters endpoints: characterization of the Ninja routes.

Literal URLs (no ``reverse``) so the same tests pin both implementations:
source detail (languages query, viewer-aware nested novel), chapter content
(content/unavailable profiles), chapters list (``around``/search), gallery
and the IP-keyed source vote.
"""

import json
import os
import threading
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection
from django.shortcuts import get_object_or_404
from django.test import RequestFactory, TransactionTestCase

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.models import (
    AlternativeTitle,
    Author,
    Chapter,
    Editor,
    ExternalSource,
    Novel,
    NovelAlias,
    NovelFromSource,
    NovelRating,
    NovelSimilarity,
    SourceVote,
    Tag,
    Translator,
    Volume,
)
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.models.users_models import (
    NovelBookmark,
    ReadingHistory,
    ReadingList,
    ReadingListItem,
)
from lncrawler_api.payloads.chapters import ChapterPayload
from lncrawler_api.payloads.sources import SourceDetailPayload
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.services.sources import cast_source_vote
from lncrawler_api.tests.helpers import (
    MergeTestCase,
    api_json,
    assert_same_json,
    bare_novel,
    make_novel,
    payload,
    set_adult,
)
from lncrawler_api.tests.helpers import make_source as helper_make_source
from lncrawler_api.utils.novel_resolution import get_source_or_404
from lncrawler_api.utils.query_helpers import novel_queryset, sources_queryset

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
        # The query is validated before the novel/source lookup (400 before 404).
        response = self.client.get("/novels/nope/site/?languages=xx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"],
            {"languages": ["Unsupported language: xx."]},
        )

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
        token = ApiToken.objects.create(user=user)
        data = payload(
            self.client.get(f"{self.base}/", HTTP_AUTHORIZATION=f"Token {token.key}")
        )
        self.assertEqual(data["novel"]["user_rating"], 4)
        self.assertTrue(data["novel"]["is_bookmarked"])
        self.assertIsNotNone(data["reading_history"])

    def _viewer_request(self, user: CustomUser) -> Any:
        request = RequestFactory().get(f"{self.base}/", REMOTE_ADDR="127.0.0.1")
        request.user = user
        return request

    def _expected_source_detail(self, user: CustomUser, languages: list[str]) -> Any:
        """The source detail payload the Ninja router builds, rendered with Ninja's encoder.

        Mirrors the call the router makes (same querysets, same viewer request, same languages
        context), so the only difference left to compare is Ninja's own rendering of the payload.
        """
        source = get_object_or_404(
            sources_queryset("detail", ip="127.0.0.1", user=user).filter(
                novel=self.novel
            ),
            source_slug="site",
        )
        novel_detail = novel_queryset(
            Novel.objects.filter(pk=self.novel.pk),
            user,
            profile="detail",
            ip="127.0.0.1",
        ).get()
        return api_json(
            SourceDetailPayload(
                context={
                    "request": self._viewer_request(user),
                    "languages": languages,
                    "novel": novel_detail,
                }
            ).build(source)
        )

    def _expected_chapter_content(self) -> Any:
        source = get_source_or_404(self.novel, "site")
        source.novel = self.novel
        chapter = Chapter.objects.get(novel_from_source=source, chapter_id=1)
        chapter.novel_from_source = source
        return api_json(ChapterPayload(profile="content").build(chapter))

    def _rich_viewer_fixture(self) -> tuple[CustomUser, Novel, Novel, Novel]:
        """Viewer-rated/bookmarked/history state plus nested payload material.

        Returns the viewer and the (en, adult, fr) similar novels, so the
        caller can pin the language/show_r18 effects on ``similar_novels``
        and the reading list (which also carries the adult novel).
        """
        user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="rich-reader", password="pw12345!", show_r18="no"
        )
        NovelRating.objects.create(novel=self.novel, user=user, rating=4)
        NovelBookmark.objects.create(user=user, novel=self.novel)
        chapter1 = Chapter.objects.get(novel_from_source=self.source, chapter_id=1)
        # Finished position: resume opens the next available chapter (3).
        ReadingHistory.objects.create(
            user=user,
            novel=self.novel,
            source=self.source,
            current_chapter=chapter1,
            position=0.99,
        )
        self.post_vote({"vote_type": "up"})
        helper_make_source(
            self.novel,
            external=ExternalSource.objects.create(source_name="fr-site"),
            title="Livre",
            source_url="http://fr/book",
            language="fr",
            source_slug="frsite",
        )
        self.source.authors.add(Author.objects.create(name="Rich Author"))
        self.source.editors.add(Editor.objects.create(name="Rich Editor"))
        self.source.translators.add(Translator.objects.create(name="Rich Translator"))
        self.source.alternative_titles.add(
            AlternativeTitle.objects.create(name="Rich Alt")
        )
        self.source.tags.add(
            Tag.objects.create(name="RichGenre", is_genre=True),
            Tag.objects.create(name="RichTag"),
            Tag.objects.create(name="RichAdultTag", is_adult=True),
        )
        Volume.objects.create(
            novel_from_source=self.source,
            volume_id=1,
            title="Volume One",
            start_chapter=1,
            final_chapter=3,
            chapter_count=3,
        )
        similar_en = make_novel(title="Similar EN", slug="similar-en")
        similar_adult = make_novel(title="Similar Adult", slug="similar-adult")
        set_adult(NovelFromSource.objects.get(novel=similar_adult))
        similar_fr = make_novel(title="Similar FR", slug="similar-fr", language="fr")
        NovelSimilarity.objects.create(
            from_novel=self.novel, to_novel=similar_en, similarity=0.8
        )
        NovelSimilarity.objects.create(
            from_novel=self.novel, to_novel=similar_adult, similarity=0.95
        )
        NovelSimilarity.objects.create(
            from_novel=self.novel, to_novel=similar_fr, similarity=0.9
        )
        reading_list = ReadingList.objects.create(
            title="Rich Shelf", description="Rich picks", user=user, is_public=True
        )
        ReadingListItem.objects.create(
            reading_list=reading_list, novel=self.novel, position=0, note="start"
        )
        ReadingListItem.objects.create(
            reading_list=reading_list, novel=similar_adult, position=1
        )
        ReadingListItem.objects.create(
            reading_list=reading_list, novel=similar_en, position=2
        )
        Comment.objects.create(
            chapter=chapter1, author_name="Ana", message="Rich chapter", upvotes=7
        )
        return user, similar_en, similar_adult, similar_fr

    def test_detail_and_chapter_match_their_payloads_recursively(self) -> None:
        user, similar_en, similar_adult, similar_fr = self._rich_viewer_fixture()
        self.client.force_login(user)
        scenarios: list[tuple[list[str], str]] = [
            ([], "no"),
            ([], "yes"),
            (["fr"], "no"),
            (["en", "fr"], "blur"),
        ]
        for languages, show_r18 in scenarios:
            with self.subTest(languages=languages, show_r18=show_r18):
                # The similar-novels top-up is cached per (languages, adult);
                # another test's entry must not leak into this comparison.
                cache.clear()
                cast(Any, user).show_r18 = show_r18
                user.save(update_fields=["show_r18"])
                query = "".join(f"&languages={language}" for language in languages)
                response = self.client.get(
                    f"{self.base}/?{query[1:]}" if query else f"{self.base}/"
                )
                self.assertEqual(response.status_code, 200, payload(response))
                ninja_payload = payload(response)
                novel_payload = ninja_payload["novel"]
                # The nested/viewer bits are really there, not vacuous.
                self.assertTrue(novel_payload["sources"])
                # setUp's make_novel auto-source (blank slug) plus the site
                # source plus the French one from the fixture.
                source_slugs = [s["source_slug"] for s in novel_payload["sources"]]
                self.assertIn("site", source_slugs)
                self.assertIn("frsite", source_slugs)
                self.assertEqual(novel_payload["user_rating"], 4)
                self.assertTrue(novel_payload["is_bookmarked"])
                self.assertEqual(
                    ninja_payload["reading_history"]["resume"]["chapter"]["chapter_id"],
                    3,
                )
                self.assertTrue(novel_payload["reading_lists"])
                similar_slugs = [
                    item["slug"] for item in novel_payload["similar_novels"]
                ]
                items_ids = novel_payload["reading_lists"][0]["items_ids"]
                if show_r18 == "no":
                    self.assertNotIn(similar_adult.slug, similar_slugs)
                    self.assertNotIn(str(similar_adult.pk), items_ids)
                else:
                    self.assertIn(similar_adult.slug, similar_slugs)
                    self.assertIn(str(similar_adult.pk), items_ids)
                if languages == ["fr"]:
                    self.assertIn(similar_fr.slug, similar_slugs)
                    self.assertNotIn(similar_en.slug, similar_slugs)
                expected = self._expected_source_detail(user, languages)
                assert_same_json(self, ninja_payload, expected)
        response = self.client.get(f"{self.base}/chapter/1/")
        self.assertEqual(response.status_code, 200, payload(response))
        assert_same_json(self, payload(response), self._expected_chapter_content())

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
        # Past Python's int-string digit cap, the published API reports the oversize string.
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
        manager.select_for_update.return_value.get.return_value = vote
        with patch(
            "lncrawler_api.services.sources.SourceVote",
            SimpleNamespace(objects=manager, DoesNotExist=SourceVote.DoesNotExist),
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
        # A blank body parses as {} (what clients already get).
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


class SourceVoteConcurrencyTests(TransactionTestCase):
    """Real-Postgres race for two first votes from one IP.

    ``TransactionTestCase`` (not ``TestCase``): each thread uses its own
    connection, so the fixture must be committed for the other
    connection to see it -- a ``TestCase`` transaction would hide it.
    The mock-based race test above pins the retry shape; this one pins
    the invariant under real concurrency: exactly one vote row, and
    counters matching that row (never double-counted, never an
    IntegrityError surfacing).
    """

    def setUp(self) -> None:
        self.novel = bare_novel("book", "book")
        self.source = helper_make_source(
            self.novel,
            external=ExternalSource.objects.create(source_name="site"),
            title="Book",
            source_url="http://site/book",
            source_slug="site",
        )

    def test_concurrent_first_votes_same_ip_count_once(self) -> None:
        for _round in range(3):
            SourceVote.objects.filter(source=self.source).delete()
            NovelFromSource.objects.filter(pk=self.source.pk).update(
                upvotes=0, downvotes=0
            )
            barrier = threading.Barrier(2)
            errors: list[Exception] = []

            def cast(
                vote_type: str,
                _barrier: threading.Barrier = barrier,
                _errors: list[Exception] = errors,
            ) -> None:
                try:
                    source = NovelFromSource.objects.get(pk=self.source.pk)
                    _barrier.wait(timeout=5)
                    cast_source_vote(source, "198.51.100.7", vote_type)
                except Exception as exc:  # noqa: BLE001 -- surfaced by the assertions below, not swallowed
                    _errors.append(exc)
                finally:
                    connection.close()

            threads = [
                threading.Thread(target=cast, args=(vote_type,))
                for vote_type in ("up", "down")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertFalse(
                any(thread.is_alive() for thread in threads), "vote thread hung"
            )
            self.assertFalse(errors, f"concurrent votes failed: {errors!r}")
            votes = list(
                SourceVote.objects.filter(source=self.source, ip_address="198.51.100.7")
            )
            self.assertEqual(len(votes), 1, votes)
            self.source.refresh_from_db()
            expected = (1, 0, 1) if votes[0].vote_type == "up" else (0, 1, -1)
            self.assertEqual(
                (self.source.upvotes, self.source.downvotes, self.source.vote_score),
                expected,
            )
