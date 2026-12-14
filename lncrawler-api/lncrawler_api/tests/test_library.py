"""Tests for reading lists, pagination and the library."""

import json
import uuid
from collections.abc import Iterable
from typing import Any

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from auth_app.models import CustomUser
from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    Novel,
    NovelBookmark,
    NovelFromSource,
    NovelRating,
    ReadingHistory,
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.serializers.chapter_serializers import ChapterSerializer
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingHistorySerializer,
)
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.tests.helpers import make_novel, payload
from lncrawler_api.utils.query_helpers import annotate_reading_history


class PaginationRobustnessTests(TestCase):
    def test_bad_page_param_on_novel_lists_is_400(self) -> None:
        make_novel(title="Only", slug="only", novel_path="o")
        for name in ("list_novels", "search_novels"):
            for params in ({"page": "abc"}, {"page_size": "abc"}, {"page_size": 51}):
                response = self.client.get(reverse(name), params)
                self.assertEqual(response.status_code, 400, (name, params))

    def test_bad_page_param_on_reading_lists_is_400(self) -> None:
        for params in ({"page": "abc"}, {"page_size": "abc"}, {"page_size": 101}):
            response = self.client.get(reverse("list_all_reading_lists"), params)
            self.assertEqual(response.status_code, 400, params)

    def test_reading_lists_envelope_and_past_last_page_404(self) -> None:
        response = self.client.get(reverse("list_all_reading_lists"))
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 0)
        self.assertEqual(body["results"], [])
        self.assertEqual(body["total_pages"], 1)
        past = self.client.get(reverse("list_all_reading_lists"), {"page": 2})
        self.assertEqual(past.status_code, 404)


class RateNovelValidationTests(TestCase):
    def setUp(self) -> None:
        self.novel = make_novel(title="Rated", slug="rated", novel_path="r")

    def _rate(self, data: object) -> Any:
        return self.client.post(
            reverse("rate_novel", kwargs={"novel_slug": self.novel.slug}),
            data=json.dumps(data),
            content_type="application/json",
        )

    def test_out_of_range_rating_is_a_400(self) -> None:
        for rating in (0, 6, "abc", None):
            response = self._rate({"rating": rating})
            self.assertEqual(response.status_code, 400, repr(rating))

    def test_missing_rating_is_a_400(self) -> None:
        self.assertEqual(self._rate({}).status_code, 400)

    def test_rate_returns_the_rating_summary(self) -> None:
        response = self._rate({"rating": 4})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {"avg_rating": 4.0, "rating_count": 1, "user_rating": 4},
        )


class ReadingListVisibilityTests(TestCase):
    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="owner", email="owner@example.com", password="pw12345!"
        )
        self.editor = get_user_model().objects.create_user(
            username="editor", email="editor@example.com", password="pw12345!"
        )
        self.reader = get_user_model().objects.create_user(
            username="reader", email="reader@example.com", password="pw12345!"
        )
        self.stranger = get_user_model().objects.create_user(
            username="stranger", email="stranger@example.com", password="pw12345!"
        )

        self.novel = make_novel(title="Story", slug="story", novel_path="story")
        self.private = ReadingList.objects.create(
            title="Private", user=self.owner, is_public=False
        )
        self.public = ReadingList.objects.create(
            title="Public", user=self.owner, is_public=True
        )

        ReadingListCollaborator.objects.create(
            reading_list=self.private,
            user=self.editor,
            role=ReadingListCollaborator.EDITOR,
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.private,
            user=self.reader,
            role=ReadingListCollaborator.READER,
        )

    def detail_url(self, reading_list: ReadingList) -> str:
        return reverse("reading_list_detail", kwargs={"list_id": reading_list.id})

    def test_browse_only_shows_public_lists(self) -> None:
        response = self.client.get(reverse("list_all_reading_lists"))
        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in payload(response)["results"]]
        self.assertIn("Public", titles)
        self.assertNotIn("Private", titles)

    def test_anonymous_cannot_read_private(self) -> None:
        self.assertEqual(
            self.client.get(self.detail_url(self.private)).status_code, 403
        )

    def test_anonymous_can_read_public(self) -> None:
        self.assertEqual(self.client.get(self.detail_url(self.public)).status_code, 200)

    def test_reader_can_read_private(self) -> None:
        self.client.force_login(self.reader)
        response = self.client.get(self.detail_url(self.private))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["user_role"], "reader")

    def test_reader_cannot_add_item(self) -> None:
        self.client.force_login(self.reader)
        response = self.client.post(
            reverse("add_novel_to_list", kwargs={"list_id": self.private.id}),
            {"novel_id": str(self.novel.id)},
        )
        self.assertEqual(response.status_code, 403)

    def test_editor_can_add_item_but_not_delete_or_toggle(self) -> None:
        self.client.force_login(self.editor)
        add = self.client.post(
            reverse("add_novel_to_list", kwargs={"list_id": self.private.id}),
            {"novel_id": str(self.novel.id)},
        )
        self.assertEqual(add.status_code, 201, payload(add))

        delete = self.client.delete(
            reverse("delete_reading_list", kwargs={"list_id": self.private.id})
        )
        self.assertEqual(delete.status_code, 403)

        toggle = self.client.put(
            reverse("update_reading_list", kwargs={"list_id": self.private.id}),
            data=json.dumps({"is_public": True}),
            content_type="application/json",
        )
        self.assertEqual(toggle.status_code, 403)

    def test_owner_can_toggle_visibility(self) -> None:
        self.client.force_login(self.owner)
        response = self.client.put(
            reverse("update_reading_list", kwargs={"list_id": self.private.id}),
            data=json.dumps({"is_public": True}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.private.refresh_from_db()
        self.assertTrue(self.private.is_public)

    def test_stranger_cannot_read_private(self) -> None:
        self.client.force_login(self.stranger)
        self.assertEqual(
            self.client.get(self.detail_url(self.private)).status_code, 403
        )

    def test_user_lists_include_owned_and_shared(self) -> None:
        self.client.force_login(self.editor)
        response = self.client.get(reverse("get_user_reading_lists"))
        self.assertEqual(response.status_code, 200)
        ids = {item["id"] for item in payload(response)["results"]}
        self.assertIn(str(self.private.id), ids)

    def test_novel_detail_hides_private_list_from_anonymous(self) -> None:
        ReadingListItem.objects.create(reading_list=self.private, novel=self.novel)
        ReadingListItem.objects.create(reading_list=self.public, novel=self.novel)
        response = self.client.get(
            reverse("novel_detail_by_slug", kwargs={"novel_slug": self.novel.slug})
        )
        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in payload(response)["reading_lists"]]
        self.assertIn("Public", titles)
        self.assertNotIn("Private", titles)

    def test_novel_detail_shows_private_list_to_owner(self) -> None:
        ReadingListItem.objects.create(reading_list=self.private, novel=self.novel)
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("novel_detail_by_slug", kwargs={"novel_slug": self.novel.slug})
        )
        titles = [item["title"] for item in payload(response)["reading_lists"]]
        self.assertIn("Private", titles)


class ReadingListInputValidationTests(TestCase):
    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="rlowner", email="rlowner@example.com", password="pw12345!"
        )
        self.other = get_user_model().objects.create_user(
            username="rlother", email="rlother@example.com", password="pw12345!"
        )
        self.novel = make_novel(title="One", slug="one", novel_path="one")
        self.second = make_novel(title="Two", slug="two", novel_path="two")
        self.reading_list = ReadingList.objects.create(
            title="List", user=self.owner, is_public=True
        )
        self.item = ReadingListItem.objects.create(
            reading_list=self.reading_list, novel=self.novel, position=0
        )
        ReadingListItem.objects.create(
            reading_list=self.reading_list, novel=self.second, position=1
        )
        self.client.force_login(self.owner)

    def _put_json(self, name: str, kwargs: dict[str, Any], body: dict[str, Any]) -> Any:
        return self.client.put(
            reverse(name, kwargs=kwargs),
            data=json.dumps(body),
            content_type="application/json",
        )

    def test_user_lists_invalid_query_param_is_400(self) -> None:
        response = self.client.get(
            reverse("get_user_reading_lists"), {"page_size": "abc"}
        )
        self.assertEqual(response.status_code, 400)

    def test_update_invalid_is_public_is_400(self) -> None:
        response = self._put_json(
            "update_reading_list",
            {"list_id": self.reading_list.id},
            {"is_public": "not-a-bool"},
        )
        self.assertEqual(response.status_code, 400)

    def test_add_novel_invalid_novel_id_is_400(self) -> None:
        url = reverse("add_novel_to_list", kwargs={"list_id": self.reading_list.id})
        self.assertEqual(
            self.client.post(url, {"novel_id": "not-a-uuid"}).status_code, 400
        )
        self.assertEqual(self.client.post(url, {}).status_code, 400)

    def test_update_item_negative_position_is_400(self) -> None:
        response = self._put_json(
            "update_list_item",
            {"list_id": self.reading_list.id, "item_id": self.item.id},
            {"position": -1},
        )
        self.assertEqual(response.status_code, 400)

    def test_update_item_ignores_novel_id(self) -> None:
        response = self._put_json(
            "update_list_item",
            {"list_id": self.reading_list.id, "item_id": self.item.id},
            {"novel_id": str(self.second.id), "note": "kept"},
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.item.refresh_from_db()
        self.assertEqual(self.item.novel_id, self.novel.id)
        self.assertEqual(self.item.note, "kept")

    def test_reorder_invalid_bodies_are_400(self) -> None:
        url = reverse("reorder_list_items", kwargs={"list_id": self.reading_list.id})
        items = list(self.reading_list.items.all())
        bodies: list[Any] = [
            {"id": str(items[0].id), "position": 0},
            [
                {"id": str(items[0].id), "position": 0},
                {"id": str(items[1].id), "position": 0},
            ],
            [
                {"id": str(items[0].id), "position": -1},
                {"id": str(items[1].id), "position": 1},
            ],
            [{"id": "00000000-0000-0000-0000-000000000000", "position": 0}],
        ]
        for body in bodies:
            response = self.client.post(
                url, data=json.dumps(body), content_type="application/json"
            )
            self.assertEqual(response.status_code, 400, body)

    def test_collaborator_invalid_bodies_are_400(self) -> None:
        url = reverse("manage_collaborators", kwargs={"list_id": self.reading_list.id})
        for body in (
            {},
            {"username": self.other.username, "role": "bogus"},
            {"user_id": "abc", "role": "reader"},
        ):
            response = self.client.post(
                url, data=json.dumps(body), content_type="application/json"
            )
            self.assertEqual(response.status_code, 400, body)

    def test_collaborator_role_update_invalid_is_400(self) -> None:
        collaborator = ReadingListCollaborator.objects.create(
            reading_list=self.reading_list,
            user=self.other,
            role=ReadingListCollaborator.EDITOR,
        )
        url = reverse(
            "collaborator_detail",
            kwargs={
                "list_id": self.reading_list.id,
                "collaborator_id": collaborator.id,
            },
        )
        for body in ({"role": "bogus"}, {}):
            response = self.client.put(
                url, data=json.dumps(body), content_type="application/json"
            )
            self.assertEqual(response.status_code, 400, body)


class LibraryReworkTests(TestCase):
    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="libowner", email="libowner@example.com", password="pw12345!"
        )
        self.viewer = get_user_model().objects.create_user(
            username="libviewer", email="libviewer@example.com", password="pw12345!"
        )
        self.first = make_novel(title="Alpha", slug="alpha", novel_path="alpha")
        self.second = make_novel(title="Beta", slug="beta", novel_path="beta")
        self.owner.privacy_settings = {
            "library": "public",
            "library_notes": "public",
            "library_ratings": "public",
        }
        self.owner.save()

    def _bookmark(self, novel: Novel) -> str:
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("add_novel_bookmark", kwargs={"novel_slug": novel.slug})
        )
        return str(payload(response)["id"])

    def test_custom_reorder_persists(self) -> None:
        first_id = self._bookmark(self.first)
        second_id = self._bookmark(self.second)

        response = self.client.post(
            reverse("reorder_library"),
            data=json.dumps(
                [
                    {"id": second_id, "position": 0},
                    {"id": first_id, "position": 1},
                ]
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")

        listed = self.client.get(reverse("list_bookmarked_novels"))
        titles = [
            item["suggested_source"]["title"] for item in payload(listed)["results"]
        ]
        self.assertEqual(titles, ["Beta", "Alpha"])

    def test_folder_assignment_and_filter(self) -> None:
        self.client.force_login(self.owner)
        created = self.client.post(
            reverse("api:library_folders"),
            data=json.dumps({"name": "Favorites"}),
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, payload(created))
        folder_id = payload(created)["id"]

        bookmark_id = self._bookmark(self.first)
        assigned = self.client.patch(
            reverse("update_library_item", kwargs={"bookmark_id": bookmark_id}),
            data=json.dumps({"folder": folder_id, "note": "great read"}),
            content_type="application/json",
        )
        self.assertEqual(assigned.status_code, 200, payload(assigned))
        self.assertEqual(str(payload(assigned)["novel"]), str(self.first.id))
        self.assertEqual(str(payload(assigned)["folder"]), str(folder_id))
        self.assertEqual(payload(assigned)["note"], "great read")

        filtered = self.client.get(
            reverse("list_bookmarked_novels"), {"folder": folder_id}
        )
        self.assertEqual(
            [
                item["suggested_source"]["title"]
                for item in payload(filtered)["results"]
            ],
            ["Alpha"],
        )
        self.assertEqual(payload(filtered)["results"][0]["note"], "great read")
        self.assertEqual(payload(filtered)["folders"][0]["count"], 1)

    def test_bookmark_create_then_idempotent_create(self) -> None:
        self.client.force_login(self.owner)
        created = self.client.post(
            reverse("add_novel_bookmark", kwargs={"novel_slug": self.first.slug})
        )
        self.assertEqual(created.status_code, 201, payload(created))
        body = payload(created)
        self.assertEqual(str(body["novel"]), str(self.first.id))
        self.assertIsNone(body["folder"])
        self.assertIsNone(body["note"])

        again = self.client.post(
            reverse("add_novel_bookmark", kwargs={"novel_slug": self.first.slug})
        )
        self.assertEqual(again.status_code, 200, payload(again))
        self.assertEqual(payload(again)["id"], body["id"])

    def test_remove_bookmark_is_an_empty_204(self) -> None:
        self._bookmark(self.first)
        removed = self.client.delete(
            reverse("remove_novel_bookmark", kwargs={"novel_slug": self.first.slug})
        )
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")
        self.assertFalse(
            NovelBookmark.objects.filter(user=self.owner, novel=self.first).exists()
        )

    def test_pin_returns_the_pin_resource(self) -> None:
        self.client.force_login(self.owner)
        created = self.client.post(
            reverse("pinned_novel", kwargs={"novel_id": self.first.id})
        )
        self.assertEqual(created.status_code, 201, payload(created))
        body = payload(created)
        self.assertEqual(str(body["novel"]), str(self.first.id))

        again = self.client.post(
            reverse("pinned_novel", kwargs={"novel_id": self.first.id})
        )
        self.assertEqual(again.status_code, 200, payload(again))
        self.assertEqual(payload(again)["id"], body["id"])

        removed = self.client.delete(
            reverse("pinned_novel", kwargs={"novel_id": self.first.id})
        )
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")

    def test_public_mirror_shows_owner_rating_not_viewer(self) -> None:
        self._bookmark(self.first)
        self.client.post(
            reverse("rate_novel", kwargs={"novel_slug": self.first.slug}),
            data=json.dumps({"rating": 4}),
            content_type="application/json",
        )
        NovelRating.objects.create(novel=self.first, user=self.viewer, rating=5)
        NovelRating.objects.create(novel=self.first, ip_address="9.9.9.9", rating=1)

        self.client.force_login(self.viewer)
        response = self.client.get(
            reverse("user_library", kwargs={"username": self.owner.username})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["results"][0]["user_rating"], 4)

    def test_public_mirror_hides_rating_when_private(self) -> None:
        self._bookmark(self.first)
        self.client.post(
            reverse("rate_novel", kwargs={"novel_slug": self.first.slug}),
            data=json.dumps({"rating": 4}),
            content_type="application/json",
        )
        self.owner.privacy_settings = {
            **self.owner.privacy_settings,
            "library_ratings": "private",
        }
        self.owner.save()

        self.client.force_login(self.viewer)
        response = self.client.get(
            reverse("user_library", kwargs={"username": self.owner.username})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertIsNone(payload(response)["results"][0]["user_rating"])


LIBRARY_ITEM_KEYS = {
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
}
LIBRARY_SOURCE_KEYS = {
    "title",
    "source_slug",
    "novel_slug",
    "novel_id",
    "cover_min_url",
    "available_chapters_count",
    "latest_available_chapter",
    "is_adult",
}
LIBRARY_HISTORY_KEYS = {
    "source_slug",
    "source_name",
    "current_chapter",
    "position",
    "unread_chapters",
    "source_latest_chapter",
    "resume",
}


class LibraryFixtures(TestCase):
    """Bookmarked novels for the library tests. Needs ``self.owner`` and ``self.novel_count``."""

    owner: CustomUser
    novel_count: int

    def _bookmarked_novel(
        self,
        current: int | None = None,
        without: Iterable[int] = (),
        reader: CustomUser | None = None,
    ) -> dict[int, Chapter]:
        """A novel bookmarked by the owner, with one source holding chapters 1-5, those in ``without`` having
        no content, and a history for ``reader`` (the owner by default) whose current chapter is
        ``current`` (a chapter number) when given."""
        self.novel_count += 1
        number = self.novel_count
        novel = make_novel(
            title=f"Novel {number}",
            slug=f"novel-{number}",
            novel_path=f"novel-{number}",
        )
        canonical = novel.canonical_source
        assert canonical is not None
        source = NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(
                source_name=f"Source {number}"
            ),
            title=canonical.title,
            source_url=f"http://source/{number}",
            source_slug=f"source-{number}",
            language="en",
            status="Ongoing",
            synopsis="",
        )
        chapters = {
            chapter_number: Chapter.objects.create(
                novel_from_source=source,
                chapter_id=chapter_number,
                url=f"http://source/{number}/{chapter_number}",
                title=f"Chapter {chapter_number}",
                volume_title="Book One" if chapter_number < 4 else None,
                has_content=chapter_number not in without,
            )
            for chapter_number in range(1, 6)
        }
        refresh_chapter_stats([source.pk])
        NovelBookmark.objects.create(user=self.owner, novel=novel)
        if current is not None:
            ReadingHistory.objects.create(
                user=reader or self.owner,
                novel=novel,
                source=source,
                current_chapter=chapters[current],
            )
        return chapters

    def _library_by_title(self) -> dict[str, Any]:
        response = self.client.get(reverse("list_bookmarked_novels"))
        self.assertEqual(response.status_code, 200, payload(response))
        return {
            item["suggested_source"]["title"]: item["reading_history"]
            for item in payload(response)["results"]
        }

    def _query_count(self, url: str) -> int:
        with CaptureQueriesContext(connection) as context:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200, payload(response))
        return len(context.captured_queries)

    def _public_library_url(self) -> str:
        return reverse("user_library", kwargs={"username": self.owner.username})


class LibraryReadingHistoryTests(LibraryFixtures, TestCase):
    """Latest and unread chapters of a library card's reading history, and a query count that stays flat
    as the library grows."""

    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="histlib", email="histlib@example.com", password="pw12345!"
        )
        self.viewer = get_user_model().objects.create_user(
            username="histviewer", email="histviewer@example.com", password="pw12345!"
        )
        self.owner.privacy_settings = {
            "library": "public",
            "library_notes": "public",
            "library_ratings": "public",
        }
        self.owner.save()
        self.client.force_login(self.owner)
        self.novel_count = 0

    def test_latest_and_unread_chapters(self) -> None:
        chapters = self._bookmarked_novel(current=1, without=(2,))
        self._bookmarked_novel(current=5)
        self._bookmarked_novel(current=1, without=(2, 3))
        self._bookmarked_novel(current=2, without=(5,))

        histories = self._library_by_title()

        # The unread count only counts content chapters.
        self.assertEqual(
            histories["Novel 1"]["source_latest_chapter"],
            dict(ChapterSerializer(chapters[5]).data),
        )
        self.assertEqual(histories["Novel 1"]["unread_chapters"], 3)
        self.assertIn("resume", histories["Novel 1"])

        # The current chapter is the latest one: nothing is unread.
        self.assertEqual(histories["Novel 2"]["source_latest_chapter"]["chapter_id"], 5)
        self.assertEqual(histories["Novel 2"]["unread_chapters"], 0)

        # Gaps 2 and 3 are not content: only 4 and 5 are unread.
        self.assertEqual(histories["Novel 3"]["unread_chapters"], 2)

        # Chapter 5 has no content, so the latest available one is 4.
        self.assertEqual(histories["Novel 4"]["source_latest_chapter"]["chapter_id"], 4)
        self.assertEqual(histories["Novel 4"]["unread_chapters"], 2)

    def test_resume_skips_gaps_on_the_detail_history(self) -> None:
        """Once the user has finished the current chapter, resume opens the next one with content, past the
        gap; the detail profile carries it."""
        chapters = self._bookmarked_novel(current=1, without=(2,))
        ReadingHistory.objects.filter(user=self.owner).update(position=1)
        history = annotate_reading_history(
            ReadingHistory.objects.filter(user=self.owner).select_related(
                "source__latest_available_chapter", "novel", "current_chapter"
            )
        ).get()

        data = ReadingHistorySerializer(history, profile="detail").data

        self.assertEqual(
            data["resume"],
            {"chapter": dict(ChapterSerializer(chapters[3]).data), "progress": 0},
        )

    def test_query_count_does_not_grow_with_bookmarks(self) -> None:
        self._bookmarked_novel(current=1, without=(2,))
        self._bookmarked_novel(current=2)
        with_two = self._query_counts()

        for _ in range(4):
            self._bookmarked_novel(current=3, without=(4,))
        with_six = self._query_counts()

        self.assertEqual(with_six, with_two)

    def _query_counts(self) -> dict[str, int]:
        """Query counts of the owner's own library, and of another viewer's public mirror of it."""
        counts = {"owner list": self._query_count(reverse("list_bookmarked_novels"))}
        counts["owner mirror"] = self._query_count(self._public_library_url())
        self.client.force_login(self.viewer)
        counts["viewer mirror"] = self._query_count(self._public_library_url())
        self.client.force_login(self.owner)
        return counts


class LibraryPayloadContractTests(LibraryFixtures, TestCase):
    """The exact keys of a library item and of the source and history it embeds."""

    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="contractlib", email="contractlib@example.com", password="pw12345!"
        )
        self.viewer = get_user_model().objects.create_user(
            username="contractviewer",
            email="contractviewer@example.com",
            password="pw12345!",
        )
        self.owner.privacy_settings = {"library": "public"}
        self.owner.save()
        self.novel_count = 0

    def _assert_item_keys(self, item: dict[str, Any], with_history: bool) -> None:
        self.assertEqual(set(item), LIBRARY_ITEM_KEYS)
        self.assertEqual(set(item["suggested_source"]), LIBRARY_SOURCE_KEYS)
        if with_history:
            self.assertEqual(set(item["reading_source"]), LIBRARY_SOURCE_KEYS)
            self.assertEqual(set(item["reading_history"]), LIBRARY_HISTORY_KEYS)
        else:
            self.assertIsNone(item["reading_source"])
            self.assertIsNone(item["reading_history"])

    def test_owner_endpoints_emit_the_library_keys(self) -> None:
        self._bookmarked_novel(current=2)
        self.client.force_login(self.owner)

        # Progress is on the private list only; the public mirror has none, even for its owner.
        for url, with_history in (
            (reverse("list_bookmarked_novels"), True),
            (self._public_library_url(), False),
        ):
            with self.subTest(url=url):
                item = payload(self.client.get(url))["results"][0]
                self._assert_item_keys(item, with_history=with_history)

    def test_other_viewers_get_the_same_keys_without_progress(self) -> None:
        self._bookmarked_novel(current=2)

        self.client.force_login(self.viewer)
        item = payload(self.client.get(self._public_library_url()))["results"][0]
        self._assert_item_keys(item, with_history=False)

        self.client.logout()
        item = payload(self.client.get(self._public_library_url()))["results"][0]
        self._assert_item_keys(item, with_history=False)


class LibraryProgressVisibilityTests(LibraryFixtures, TestCase):
    """Reading progress is the owner's alone: other viewers and anonymous visitors see none of it."""

    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="progowner", email="progowner@example.com", password="pw12345!"
        )
        self.viewer = get_user_model().objects.create_user(
            username="progviewer", email="progviewer@example.com", password="pw12345!"
        )
        self.owner.privacy_settings = {"library": "public"}
        self.owner.save()
        self.novel_count = 0

    def test_owner_sees_own_progress_on_the_private_list_only(self) -> None:
        self._bookmarked_novel(current=2)
        self.client.force_login(self.owner)

        private = payload(self.client.get(reverse("list_bookmarked_novels")))[
            "results"
        ][0]
        self.assertEqual(private["reading_history"]["current_chapter"]["chapter_id"], 2)
        self.assertEqual(private["reading_source"]["source_slug"], "source-1")

        public = payload(self.client.get(self._public_library_url()))["results"][0]
        self.assertIsNone(public["reading_history"])
        self.assertIsNone(public["reading_source"])

    def test_other_user_sees_no_progress_even_with_own_history(self) -> None:
        chapters = self._bookmarked_novel(current=2)
        source = chapters[1].novel_from_source
        NovelBookmark.objects.create(user=self.viewer, novel=source.novel)
        ReadingHistory.objects.create(
            user=self.viewer,
            novel=source.novel,
            source=source,
            current_chapter=chapters[3],
        )

        self.client.force_login(self.viewer)
        item = payload(self.client.get(self._public_library_url()))["results"][0]

        self.assertIsNone(item["reading_history"])
        self.assertIsNone(item["reading_source"])
        # The bookmark button state is the viewer's own.
        self.assertTrue(item["is_bookmarked"])
        self.assertEqual(item["suggested_source"]["source_slug"], "source-1")

    def test_anonymous_sees_no_progress(self) -> None:
        self._bookmarked_novel(current=2)

        item = payload(self.client.get(self._public_library_url()))["results"][0]

        self.assertIsNone(item["reading_history"])
        self.assertIsNone(item["reading_source"])
        self.assertFalse(item["is_bookmarked"])


class UsersInputValidationTests(TestCase):
    """Strict input validation of the library and user-search endpoints: an
    invalid body field or query param is a 400, never a silent default."""

    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(
            username="inputowner", email="inputowner@example.com", password="pw12345!"
        )
        self.other = get_user_model().objects.create_user(
            username="searchable", email="searchable@example.com", password="pw12345!"
        )
        self.novel = make_novel(title="Alpha", slug="alpha-input", novel_path="a-i")
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("add_novel_bookmark", kwargs={"novel_slug": self.novel.slug})
        )
        self.bookmark_id = str(payload(response)["id"])

    def test_library_invalid_query_params_are_400(self) -> None:
        for params in (
            {"sort": "bogus"},
            {"folder": "not-a-uuid"},
            {"page": "abc"},
            {"page_size": "0"},
            {"page_size": "101"},
            {"languages": "xx"},
        ):
            with self.subTest(params=params):
                response = self.client.get(reverse("list_bookmarked_novels"), params)
                self.assertEqual(response.status_code, 400, payload(response))

    def test_folder_blank_and_duplicate_names_are_400(self) -> None:
        blank = self.client.post(
            reverse("api:library_folders"),
            data=json.dumps({"name": "   "}),
            content_type="application/json",
        )
        self.assertEqual(blank.status_code, 400, payload(blank))

        created = self.client.post(
            reverse("api:library_folders"),
            data=json.dumps({"name": "Favorites"}),
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, payload(created))
        folder_id = payload(created)["id"]
        duplicate = self.client.post(
            reverse("api:library_folders"),
            data=json.dumps({"name": "Favorites"}),
            content_type="application/json",
        )
        self.assertEqual(duplicate.status_code, 400, payload(duplicate))

        renamed_same = self.client.put(
            reverse("api:library_folder_detail", kwargs={"folder_id": folder_id}),
            data=json.dumps({"name": "Favorites"}),
            content_type="application/json",
        )
        self.assertEqual(renamed_same.status_code, 200, payload(renamed_same))

    def test_update_library_item_invalid_folder_is_400(self) -> None:
        bad = self.client.patch(
            reverse("update_library_item", kwargs={"bookmark_id": self.bookmark_id}),
            data=json.dumps({"folder": "not-a-uuid"}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400, payload(bad))

        unknown = self.client.patch(
            reverse("update_library_item", kwargs={"bookmark_id": self.bookmark_id}),
            data=json.dumps({"folder": str(uuid.uuid4())}),
            content_type="application/json",
        )
        self.assertEqual(unknown.status_code, 404, payload(unknown))

    def test_reorder_invalid_entries_are_400(self) -> None:
        for body in (
            {"id": self.bookmark_id, "position": 0},
            [{"id": self.bookmark_id, "position": -1}],
            [{"id": self.bookmark_id}],
            [{"id": str(uuid.uuid4()), "position": 0}],
        ):
            with self.subTest(body=body):
                response = self.client.post(
                    reverse("reorder_library"),
                    data=json.dumps(body),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400, payload(response))

    def test_search_users_short_query_is_400_and_missing_is_empty(self) -> None:
        short = self.client.get(reverse("search_users"), {"q": "a"})
        self.assertEqual(short.status_code, 400, payload(short))

        missing = self.client.get(reverse("search_users"))
        self.assertEqual(missing.status_code, 200, payload(missing))
        self.assertEqual(payload(missing), [])

        found = self.client.get(reverse("search_users"), {"q": "sear"})
        self.assertEqual(found.status_code, 200, payload(found))
        self.assertEqual([u["username"] for u in payload(found)], ["searchable"])


ENVELOPE_KEYS = {"count", "next", "previous", "total_pages", "results"}


class MigratedEnvelopeTests(TestCase):
    """The shared pagination envelope on the library and profile lists."""

    def setUp(self) -> None:
        self.owner = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="envowner", email="envowner@example.com", password="pw12345!"
        )
        self.owner.privacy_settings = {
            "library": "public",
            "library_notes": "public",
            "library_ratings": "public",
            "reviews": "public",
            "reading_lists": "public",
        }
        self.owner.save()
        self.novel = make_novel(title="Env", slug="env-novel", novel_path="env")
        NovelBookmark.objects.create(user=self.owner, novel=self.novel)
        ReadingList.objects.create(user=self.owner, title="Env list", is_public=True)
        self.client.force_login(self.owner)

    def _assert_envelope(
        self, url: str, *, extra_keys: frozenset[str] = frozenset()
    ) -> None:
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(set(payload(response)), ENVELOPE_KEYS | extra_keys)
        self.assertEqual(payload(response)["total_pages"], 1)

    def test_library_envelope_own_and_public(self) -> None:
        self._assert_envelope(
            reverse("list_bookmarked_novels"),
            extra_keys=frozenset({"folders", "sort", "recommendations"}),
        )
        self._assert_envelope(
            reverse("user_library", kwargs={"username": "envowner"}),
            extra_keys=frozenset({"folders", "sort"}),
        )
        # A paginated sort keeps the same keys, and bad paging is strict.
        url = reverse("list_bookmarked_novels")
        self.assertEqual(self.client.get(url, {"sort": "title"}).status_code, 200)
        self.assertEqual(
            self.client.get(url, {"sort": "title", "page_size": "101"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(url, {"sort": "title", "page": "2"}).status_code, 404
        )
        # The unpaginated custom sort validates paging too.
        self.assertEqual(self.client.get(url, {"page": "abc"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"page": 2}).status_code, 404)

    def test_profile_reviews_and_reading_lists_envelope(self) -> None:
        from lncrawler_api.models.reviews_models import Review

        Review.objects.create(
            novel=self.novel, user=self.owner, title="T", content="C", rating=4
        )
        self._assert_envelope(
            reverse("profile_user_reviews", kwargs={"username": "envowner"})
        )
        self._assert_envelope(
            reverse("profile_user_reading_lists", kwargs={"username": "envowner"})
        )
        reviews_url = reverse("profile_user_reviews", kwargs={"username": "envowner"})
        self.assertEqual(
            self.client.get(reviews_url, {"page_size": 51}).status_code, 400
        )
        self.assertEqual(self.client.get(reviews_url, {"page": 2}).status_code, 404)
