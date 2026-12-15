"""The source chapter list: the page holding a given chapter (``around``), the count and pages, and the
``has_volumes`` flag."""

import json
from collections.abc import Iterable
from typing import Any

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from lncrawler_api.models import Chapter
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.tests.helpers import make_novel, make_source, payload


class ChapterListTests(TestCase):
    def setUp(self) -> None:
        self.novel = make_novel("Rising", "rising")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="reader", password="pw12345!"
        )

    def add_chapters(
        self, numbers: Iterable[int], volume: int = 0, volume_title: str | None = None
    ) -> None:
        for number in numbers:
            Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=number,
                url=f"http://rising/{number}",
                title=f"Chapter {number}",
                volume=volume,
                volume_title=volume_title,
            )
        # The list reads the stored chapter count of the source
        refresh_chapter_stats([self.source.pk])

    def get_chapters(self, **params: Any) -> Any:
        url = reverse(
            "api:novel_chapters_by_source",
            kwargs={"novel_slug": "rising", "source_slug": "site"},
        )
        return self.client.get(url, params)

    def test_envelope_and_extras_keys(self) -> None:
        self.add_chapters(range(1, 36))
        data = payload(self.get_chapters(page_size=10))
        self.assertEqual(
            set(data),
            {
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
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
            },
        )

    def test_around_returns_the_page_holding_the_chapter(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(page_size=10, around=25)
        data = payload(response)
        self.assertEqual(data["count"], 35)
        self.assertEqual(data["total_pages"], 4)
        self.assertEqual(data["results"][0]["chapter_id"], 21)
        self.assertEqual(data["page"], 3)
        # Page 3 of 4, told by the neighbours: previous is page 2, next is page 4
        self.assertIn("page=2", data["previous"])
        self.assertIn("page=4", data["next"])

    def test_around_between_chapters_uses_the_last_one_below(self) -> None:
        self.add_chapters([1, 5, 9, 13, 17, 21])
        response = self.get_chapters(page_size=2, around=12)
        # 9 is the last chapter <= 12: the 3rd of 6, so page 2 of 2-per-page
        self.assertEqual(
            [c["chapter_id"] for c in payload(response)["results"]], [9, 13]
        )

    def test_around_zero_is_rejected(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(page_size=10, around=0)
        self.assertEqual(response.status_code, 400)

    def test_around_past_the_last_chapter_is_the_last_page(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(page_size=10, around=9999)
        data = payload(response)
        self.assertEqual(
            [c["chapter_id"] for c in data["results"]], [31, 32, 33, 34, 35]
        )
        self.assertIsNone(data["next"])
        self.assertIn("page=3", data["previous"])

    def test_around_is_ignored_when_page_is_given(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(page=2, page_size=10, around=25)
        self.assertEqual(payload(response)["page"], 2)
        self.assertEqual(payload(response)["results"][0]["chapter_id"], 11)

    def test_around_is_ignored_while_searching(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(search="Chapter 3", page_size=10, around=25)
        data = payload(response)
        self.assertIsNone(data["previous"])
        self.assertEqual(data["count"], 7)

    def test_invalid_around_is_rejected(self) -> None:
        self.add_chapters(range(1, 36))
        for raw in ["abc", "1.5", "9" * 5000]:
            with self.subTest(around=raw):
                response = self.get_chapters(page_size=10, around=raw)
                self.assertEqual(response.status_code, 400)

    def test_around_outside_the_chapter_number_range_is_rejected(self) -> None:
        self.add_chapters(range(1, 36))
        for raw in [0, -5, 2**63]:
            with self.subTest(around=raw):
                response = self.get_chapters(page_size=10, around=raw)
                self.assertEqual(response.status_code, 400)

    def test_invalid_pagination_params_are_rejected(self) -> None:
        self.add_chapters(range(1, 36))
        cases: list[dict[str, Any]] = [
            {"page": "abc"},
            {"page": 0},
            {"page_size": "abc"},
            {"page_size": 0},
            {"page_size": 501},
        ]
        for params in cases:
            with self.subTest(params=params):
                response = self.get_chapters(**params)
                self.assertEqual(response.status_code, 400)
                if "page" in params:
                    self.assertIn("page", payload(response)["errors"])
                if "page_size" in params:
                    self.assertIn("page_size", payload(response)["errors"])

    def test_page_past_the_last_is_404(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(page=5, page_size=10)
        self.assertEqual(response.status_code, 404)

    def test_vote_rejects_an_unknown_vote_type(self) -> None:
        url = reverse(
            "api:vote_source",
            kwargs={"novel_slug": "rising", "source_slug": "site"},
        )
        response = self.client.post(
            url,
            json.dumps({"vote_type": "sideways"}).encode(),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_vote_returns_the_vote_summary(self) -> None:
        url = reverse(
            "api:vote_source",
            kwargs={"novel_slug": "rising", "source_slug": "site"},
        )
        response = self.client.post(
            url,
            json.dumps({"vote_type": "up"}).encode(),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {"upvotes": 1, "downvotes": 0, "vote_score": 1, "user_vote": "up"},
        )

    def test_source_detail_rejects_an_unsupported_language(self) -> None:
        url = reverse(
            "api:source_detail",
            kwargs={"novel_slug": "rising", "source_slug": "site"},
        )
        response = self.client.get(url, {"languages": "xx"})
        self.assertEqual(response.status_code, 400)

    def test_has_volumes_false_for_one_untitled_volume(self) -> None:
        self.add_chapters(range(1, 4))
        self.assertFalse(payload(self.get_chapters())["has_volumes"])

    def test_has_volumes_true_for_several_volumes(self) -> None:
        self.add_chapters([1, 2], volume=1)
        self.add_chapters([3, 4], volume=2)
        self.assertTrue(payload(self.get_chapters())["has_volumes"])

    def test_has_volumes_true_for_one_titled_volume(self) -> None:
        self.add_chapters([1, 2], volume=1, volume_title="Book One")
        self.assertTrue(payload(self.get_chapters())["has_volumes"])

    def test_has_volumes_false_for_empty_volume_title(self) -> None:
        self.add_chapters([1, 2], volume=1, volume_title="")
        self.assertFalse(payload(self.get_chapters())["has_volumes"])

    def test_count_and_total_pages_without_search(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(page_size=10)
        self.assertEqual(payload(response)["count"], 35)
        self.assertEqual(payload(response)["total_pages"], 4)
        self.assertIsNone(payload(response)["previous"])

    def test_count_and_total_pages_with_search(self) -> None:
        self.add_chapters(range(1, 36))
        response = self.get_chapters(search="Chapter 3", page_size=5)
        self.assertEqual(payload(response)["count"], 7)
        self.assertEqual(payload(response)["total_pages"], 2)

    def test_count_is_the_chapters_of_the_source_not_only_the_ones_with_content(
        self,
    ) -> None:
        self.add_chapters(range(1, 4))
        Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=4,
            url="http://rising/4",
            title="Gap",
        )
        refresh_chapter_stats([self.source.pk])
        self.assertEqual(payload(self.get_chapters())["count"], 4)

    def test_has_volumes_false_without_chapters(self) -> None:
        response = self.get_chapters()
        self.assertEqual(payload(response)["count"], 0)
        self.assertFalse(payload(response)["has_volumes"])

    def test_has_volumes_true_for_a_named_volume_among_untitled_ones(self) -> None:
        self.add_chapters([1, 2])
        Chapter.objects.filter(chapter_id=2).update(volume_title="Prologue")
        self.assertTrue(payload(self.get_chapters())["has_volumes"])

    def test_empty_source_has_one_empty_page(self) -> None:
        data = payload(self.get_chapters())
        self.assertEqual((data["count"], data["total_pages"]), (0, 1))
        self.assertEqual(data["results"], [])
