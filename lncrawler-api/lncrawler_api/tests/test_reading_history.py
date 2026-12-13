"""The reading history list: the viewer's entries newest first, paginated, with entries
deletable by their owner."""

import uuid
from datetime import timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from auth_app.models import CustomUser
from lncrawler_api.models import ReadingHistory
from lncrawler_api.tests.helpers import make_novel, set_adult


class ReadingHistoryListTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(
            username="reader", email="reader@example.com", password="pw12345!"
        )
        self.client.force_login(self.user)
        self.now = timezone.now()
        self.novel = make_novel(title="Foo", slug="foo")
        self.source = self.novel.sources.get()

    def read(
        self, slug: str, days_ago: int, user: CustomUser | None = None
    ) -> ReadingHistory:
        """A reading entry for the novel ``slug`` (created on first use), last read ``days_ago`` days ago."""
        novel = (
            self.novel
            if slug == self.novel.slug
            else make_novel(title=slug.title(), slug=slug)
        )
        entry = ReadingHistory.objects.create(
            user=user or self.user,
            novel=novel,
            source=novel.sources.get(),
        )
        ReadingHistory.objects.filter(pk=entry.pk).update(
            last_read_at=self.now - timedelta(days=days_ago)
        )
        return entry

    def history(self, query: str = "") -> Any:
        return self.client.get(reverse("list_reading_history") + query)

    def test_read_item_has_kind_and_at(self) -> None:
        self.read("bar", days_ago=3)

        item = self.history("?kind=read").json()["results"][0]

        self.assertEqual(item["kind"], "read")
        self.assertEqual(item["slug"], "bar")
        self.assertIn("at", item)

    def test_newest_first_and_unknown_kind_is_all(self) -> None:
        self.read("bar", days_ago=2)
        self.read("foo", days_ago=1)

        self.assertEqual(
            [i["slug"] for i in self.history().json()["results"]], ["foo", "bar"]
        )
        self.assertEqual(
            [i["slug"] for i in self.history("?kind=read").json()["results"]],
            ["foo", "bar"],
        )
        self.assertEqual(
            [i["slug"] for i in self.history("?kind=nope").json()["results"]],
            ["foo", "bar"],
        )
        # `listen` is the value real old clients sent; it is ignored like any other kind.
        self.assertEqual(
            [i["slug"] for i in self.history("?kind=listen").json()["results"]],
            ["foo", "bar"],
        )

    def test_query_count_is_constant_regardless_of_row_count(self) -> None:
        self.read("bar", days_ago=2)
        self.read("foo", days_ago=1)
        with CaptureQueriesContext(connection) as captured:
            self.history()
        expected = len(captured.captured_queries)

        for index in range(3):
            self.read(f"extra-{index}", days_ago=index + 3)
        with self.assertNumQueries(expected):
            response = self.history()
        self.assertEqual(len(response.json()["results"]), 5)

    def test_pagination(self) -> None:
        for index in range(21):
            self.read(f"book-{index}", days_ago=index + 1)

        first = self.history().json()
        second = self.history("?page=2").json()

        self.assertEqual(
            set(first), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(first["count"], 21)
        self.assertEqual(first["total_pages"], 2)
        self.assertIsNotNone(first["next"])
        self.assertIsNone(first["previous"])
        self.assertEqual(len(first["results"]), 20)
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(self.history("?page=3").status_code, 404)

    def test_entries_sharing_a_timestamp_are_paged_without_repeats(self) -> None:
        self.read("bar", days_ago=1)
        self.read("baz", days_ago=1)

        first = self.history("?page_size=1").json()
        second = self.history("?page_size=1&page=2").json()

        self.assertEqual(first["count"], 2)
        self.assertEqual(len(first["results"]), 1)
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(
            sorted(item["slug"] for item in first["results"] + second["results"]),
            ["bar", "baz"],
        )

    def test_invalid_pagination_params_are_400(self) -> None:
        for query in ("?page=abc", "?page=0", "?page_size=abc", "?page_size=51"):
            with self.subTest(query=query):
                self.assertEqual(self.history(query).status_code, 400)

    def test_other_users_entries_are_invisible(self) -> None:
        other = get_user_model().objects.create_user(
            username="other", email="other@example.com", password="pw12345!"
        )
        self.read("bar", days_ago=1, user=other)

        self.assertEqual(self.history().json()["results"], [])

    def test_adult_entry_hidden_for_show_r18_no(self) -> None:
        set_adult(self.source, True)
        ReadingHistory.objects.create(
            user=self.user, novel=self.novel, source=self.source
        )
        self.user.show_r18 = "no"
        self.user.save()

        self.assertEqual(self.history().json()["results"], [])

    def test_owner_deletes_reading_entry(self) -> None:
        entry = self.read("bar", days_ago=1)

        response = self.client.delete(
            reverse("delete_reading_history", args=[entry.pk])
        )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(ReadingHistory.objects.filter(pk=entry.pk).exists())

    def test_other_users_entry_is_404_and_kept(self) -> None:
        other = get_user_model().objects.create_user(
            username="other", email="other@example.com", password="pw12345!"
        )
        entry = self.read("bar", days_ago=1, user=other)

        response = self.client.delete(
            reverse("delete_reading_history", args=[entry.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(ReadingHistory.objects.filter(pk=entry.pk).exists())

    def test_unknown_entry_is_404(self) -> None:
        response = self.client.delete(
            reverse("delete_reading_history", args=[uuid.uuid4()])
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Reading history entry not found")

    def test_delete_needs_a_login(self) -> None:
        entry = self.read("bar", days_ago=1)
        self.client.logout()

        response = self.client.delete(
            reverse("delete_reading_history", args=[entry.pk])
        )

        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(ReadingHistory.objects.filter(pk=entry.pk).exists())
