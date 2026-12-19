"""Characterization of the library / reading-history / reader-settings domain.

Written against DRF first: every operation's exact status and body for
success, validation errors, query params and auth, plus replays of the
exact payload shapes the frontend sends (``buildLibraryParams`` blank
omissions, PATCH ``{"folder": null}`` / ``{"note": ""}``, the top-level
reorder array, ``{"progress": ...}`` position saves, reader-settings
``base_revision: null``). The same tests must stay green on Django Ninja.
Literal paths are used so the file survives the framework switch.
"""

import json
import uuid
from typing import Any, cast

from django.test import RequestFactory, TestCase

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.models import (
    Chapter,
    Novel,
    NovelAlias,
    NovelBookmark,
    NovelFromSource,
)
from lncrawler_api.models.users_models import LibraryFolder, ReadingHistory
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingHistorySerializer,
)
from lncrawler_api.serializers.users_serializers import (
    ReadingHistoryListItemSerializer,
)
from lncrawler_api.services.reading_history import history_queryset
from lncrawler_api.tests.helpers import (
    assert_same_json,
    drf_json,
    make_novel,
    payload,
)
from lncrawler_api.tests.test_reading_position import make_novel_with_sources
from lncrawler_api.utils.query_helpers import novel_queryset

LIBRARY_URL = "/users/bookmarks/novels/"
ITEMS_URL = "/users/library/items/{bookmark_id}/"
REORDER_URL = "/users/library/reorder/"
READER_LIST_URL = "/users/reader-settings/"
READER_SLOT_URL = "/users/reader-settings/{slot}/"
HISTORY_URL = "/users/reading-history/"
POSITION_URL = "/users/reading-history/position/{novel}/{source}/chapter/{chapter}/"


def _add_url(slug: str) -> str:
    return f"/users/bookmarks/novels/{slug}/add/"


def _remove_url(slug: str) -> str:
    return f"/users/bookmarks/novels/{slug}/remove/"


def _delete_history_url(history_id: Any) -> str:
    return f"/users/reading-history/{history_id}/delete/"


class LibraryContractBase(TestCase):
    def setUp(self) -> None:
        self.owner = CustomUser.objects.create_user(
            username="contractowner", email="owner@example.com", password="pw12345!"
        )
        self.other = CustomUser.objects.create_user(
            username="contractother", email="other@example.com", password="pw12345!"
        )
        self.novel = make_novel(title="Alpha", slug="alpha-contract", novel_path="a-c")
        self.second = make_novel(title="Beta", slug="beta-contract", novel_path="b-c")
        self.token = ApiToken.objects.create(user=self.owner)
        self.client.force_login(self.owner)

    def _bookmark(self, slug: str = "alpha-contract") -> str:
        response = self.client.post(
            _add_url(slug), HTTP_AUTHORIZATION=f"Token {self.token.key}"
        )
        self.assertEqual(response.status_code, 201, payload(response))
        return str(payload(response)["id"])

    def _json(self, method: str, url: str, body: Any, **kwargs: Any) -> Any:
        return getattr(self.client, method)(
            url, data=json.dumps(body), content_type="application/json", **kwargs
        )


class LibraryAuthContractTests(LibraryContractBase):
    def test_anonymous_is_401_with_token_scheme_on_every_operation(self) -> None:
        self.client.logout()
        bookmark_id = NovelBookmark.objects.create(user=self.owner, novel=self.novel).id
        calls = [
            self.client.get(LIBRARY_URL),
            self.client.post(_add_url(self.novel.slug)),
            self.client.delete(_remove_url(self.novel.slug)),
            self.client.put(ITEMS_URL.format(bookmark_id=bookmark_id)),
            self.client.patch(ITEMS_URL.format(bookmark_id=bookmark_id)),
            self.client.post(REORDER_URL),
            self.client.get(READER_LIST_URL),
            self.client.get(READER_SLOT_URL.format(slot="desktop")),
            self.client.put(READER_SLOT_URL.format(slot="desktop")),
            self.client.get(HISTORY_URL),
            self.client.delete(_delete_history_url(uuid.uuid4())),
            self.client.post(
                POSITION_URL.format(novel=self.novel.slug, source="src", chapter=1)
            ),
        ]
        for response in calls:
            self.assertEqual(response.status_code, 401, payload(response))
            self.assertEqual(
                payload(response),
                {
                    "detail": "Authentication credentials were not provided.",
                    "code": "not_authenticated",
                },
            )
            self.assertEqual(response.headers.get("WWW-Authenticate"), "Token")

    def test_token_auth_works(self) -> None:
        self.client.logout()
        response = self.client.get(
            LIBRARY_URL, HTTP_AUTHORIZATION=f"Token {self.token.key}"
        )
        self.assertEqual(response.status_code, 200, payload(response))

    def test_invalid_token_is_401(self) -> None:
        self.client.logout()
        response = self.client.get(
            LIBRARY_URL, HTTP_AUTHORIZATION="Token deadbeefdeadbeef"
        )
        self.assertEqual(response.status_code, 401, payload(response))
        self.assertEqual(payload(response)["detail"], "Invalid token.")


class LibraryQueryContractTests(LibraryContractBase):
    def test_invalid_sort_exact_body(self) -> None:
        response = self.client.get(LIBRARY_URL + "?sort=bogus")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            {
                "detail": '"bogus" is not a valid choice.',
                "code": "invalid",
                "errors": {"sort": ['"bogus" is not a valid choice.']},
            },
        )

    def test_invalid_folder_exact_body(self) -> None:
        response = self.client.get(LIBRARY_URL + "?folder=not-a-uuid")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            {
                "detail": "folder must be 'all', 'unfiled' or a folder id.",
                "code": "invalid",
                "errors": {
                    "folder": ["folder must be 'all', 'unfiled' or a folder id."]
                },
            },
        )

    def test_blank_folder_and_sort_fall_back_to_defaults(self) -> None:
        # DRF's serializer treats a blank optional value as absent.
        self._bookmark()
        blank_folder = self.client.get(LIBRARY_URL + "?folder=")
        self.assertEqual(blank_folder.status_code, 200, payload(blank_folder))
        self.assertEqual(payload(blank_folder)["count"], 1)
        blank_sort = self.client.get(LIBRARY_URL + "?sort=")
        self.assertEqual(blank_sort.status_code, 200, payload(blank_sort))
        self.assertEqual(payload(blank_sort)["sort"], "custom")
        spaces_folder = self.client.get(LIBRARY_URL + "?folder=%20%20")
        self.assertEqual(spaces_folder.status_code, 400, payload(spaces_folder))
        self.assertEqual(
            payload(spaces_folder)["errors"],
            {"folder": ["This field may not be blank."]},
        )

    def test_null_characters_in_folder_and_languages_exact(self) -> None:
        folder = self.client.get(LIBRARY_URL + "?folder=%00")
        self.assertEqual(folder.status_code, 400, payload(folder))
        self.assertEqual(
            payload(folder),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {"folder": ["Null characters are not allowed."]},
            },
        )
        languages = self.client.get(LIBRARY_URL + "?languages=en,%00fr")
        self.assertEqual(languages.status_code, 400, payload(languages))
        self.assertEqual(
            payload(languages),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {"languages": ["Null characters are not allowed."]},
            },
        )

    def test_unsupported_language_exact_body(self) -> None:
        response = self.client.get(LIBRARY_URL + "?languages=xx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            {
                "detail": "Unsupported language: xx.",
                "code": "invalid",
                "errors": {"languages": ["Unsupported language: xx."]},
            },
        )

    def test_multiple_query_errors_are_collected(self) -> None:
        response = self.client.get(LIBRARY_URL + "?sort=bogus&folder=nope&languages=xx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            {
                "detail": "folder must be 'all', 'unfiled' or a folder id.",
                "code": "invalid",
                "errors": {
                    "folder": ["folder must be 'all', 'unfiled' or a folder id."],
                    "sort": ['"bogus" is not a valid choice.'],
                    "languages": ["Unsupported language: xx."],
                },
            },
        )

    def test_repeated_query_param_last_wins(self) -> None:
        self._bookmark()
        response = self.client.get(LIBRARY_URL + "?sort=title&sort=custom")
        self.assertEqual(payload(response)["sort"], "custom")
        response = self.client.get(LIBRARY_URL + "?folder=unfiled&folder=all")
        self.assertEqual(response.status_code, 200, payload(response))

    def test_languages_repeated_comma_and_blank(self) -> None:
        self._bookmark()
        repeated = self.client.get(LIBRARY_URL + "?languages=en&languages=fr")
        self.assertEqual(repeated.status_code, 200, payload(repeated))
        comma = self.client.get(LIBRARY_URL + "?languages=en,fr")
        self.assertEqual(comma.status_code, 200, payload(comma))
        blank = self.client.get(LIBRARY_URL + "?languages=")
        self.assertEqual(blank.status_code, 200, payload(blank))
        upper = self.client.get(LIBRARY_URL + "?languages=EN")
        self.assertEqual(upper.status_code, 200, payload(upper))

    def test_bad_pagination_exact_bodies(self) -> None:
        page = self.client.get(LIBRARY_URL + "?page=abc")
        self.assertEqual(page.status_code, 400)
        self.assertEqual(
            payload(page),
            {
                "detail": "Must be a positive integer.",
                "code": "invalid",
                "errors": {"page": ["Must be a positive integer."]},
            },
        )
        size = self.client.get(LIBRARY_URL + "?page_size=101")
        self.assertEqual(size.status_code, 400)
        self.assertEqual(
            payload(size),
            {
                "detail": "Must be at most 100.",
                "code": "invalid",
                "errors": {"page_size": ["Must be at most 100."]},
            },
        )
        zero = self.client.get(LIBRARY_URL + "?page=0")
        self.assertEqual(zero.status_code, 400)
        self.assertEqual(
            payload(zero),
            {
                "detail": "Must be a positive integer.",
                "code": "invalid",
                "errors": {"page": ["Must be a positive integer."]},
            },
        )
        past = self.client.get(LIBRARY_URL + "?page=2")
        self.assertEqual(past.status_code, 404)
        self.assertEqual(payload(past)["detail"], "Invalid page.")

    # Pins {"page"} only until step R2 (LibraryQuery as a schema) makes it
    # {"sort", "page"}: the service still parses ``sort`` after Ninja has
    # rejected ``page``, so ``sort`` stays out of the errors until R2 lands.
    def test_query_validation_precedes_pagination(self) -> None:
        response = self.client.get(LIBRARY_URL + "?sort=bogus&page=abc")
        self.assertEqual(
            payload(response),
            {
                "detail": '"bogus" is not a valid choice.',
                "code": "invalid",
                "errors": {
                    "sort": ['"bogus" is not a valid choice.'],
                    "page": ["Must be a positive integer."],
                },
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_page_errors_join_other_query_errors(self) -> None:
        response = self.client.get(LIBRARY_URL + "?search=%00&page=0")
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {
                    "search": ["Null characters are not allowed."],
                    "page": ["Must be a positive integer."],
                },
            },
        )

    def test_null_characters_in_search_exact(self) -> None:
        response = self.client.get(LIBRARY_URL + "?search=a%00b")
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {"search": ["Null characters are not allowed."]},
            },
        )

    def test_search_is_trimmed(self) -> None:
        self._bookmark()
        response = self.client.get(LIBRARY_URL + "?search=%20%20alpha%20")
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["count"], 1)

    def test_frontend_library_params_replay(self) -> None:
        # buildLibraryParams: page/page_size always, blank search/folder/sort
        # omitted, languages as a repeated (explode) param list.
        self._bookmark()
        response = self.client.get(
            LIBRARY_URL + "?page=1&page_size=24&languages=en&languages=fr"
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(
            set(payload(response)),
            {
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
                "folders",
                "sort",
                "recommendations",
            },
        )


class BookmarkContractTests(LibraryContractBase):
    def test_add_via_alias_slug(self) -> None:
        NovelAlias.objects.create(slug="alpha-old-slug", novel=self.novel)
        response = self.client.post(_add_url("alpha-old-slug"))
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(str(payload(response)["novel"]), str(self.novel.id))

    def test_add_unknown_slug_is_404(self) -> None:
        response = self.client.post(_add_url("no-such-novel"))
        self.assertEqual(response.status_code, 404, payload(response))
        self.assertEqual(payload(response)["code"], "not_found")

    def test_remove_unknown_bookmark_is_404(self) -> None:
        response = self.client.delete(_remove_url(self.novel.slug))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {"detail": "Bookmark not found", "code": "not_found"},
        )

    def test_remove_other_users_bookmark_is_404(self) -> None:
        NovelBookmark.objects.create(user=self.other, novel=self.novel)
        response = self.client.delete(_remove_url(self.novel.slug))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(
            NovelBookmark.objects.filter(user=self.other, novel=self.novel).exists()
        )


class LibraryItemContractTests(LibraryContractBase):
    def _item_url(self, bookmark_id: str) -> str:
        return ITEMS_URL.format(bookmark_id=bookmark_id)

    def test_put_and_patch_absent_and_empty_body_are_noops(self) -> None:
        bookmark_id = self._bookmark()
        for method in ("put", "patch"):
            absent = getattr(self.client, method)(self._item_url(bookmark_id))
            self.assertEqual(absent.status_code, 200, payload(absent))
            empty = self._json(method, self._item_url(bookmark_id), {})
            self.assertEqual(empty.status_code, 200, payload(empty))
            self.assertIsNone(payload(empty)["note"])
            self.assertIsNone(payload(empty)["folder"])

    def test_note_blank_null_and_whitespace(self) -> None:
        bookmark_id = self._bookmark()
        blank = self._json("patch", self._item_url(bookmark_id), {"note": ""})
        self.assertEqual(blank.status_code, 200, payload(blank))
        self.assertIsNone(payload(blank)["note"])

        spaced = self._json("patch", self._item_url(bookmark_id), {"note": "  hi  "})
        self.assertEqual(payload(spaced)["note"], "  hi  ")

        null = self._json("patch", self._item_url(bookmark_id), {"note": None})
        self.assertIsNone(payload(null)["note"])

    def test_note_non_string_coercion_and_rejection(self) -> None:
        bookmark_id = self._bookmark()
        numeric = self._json("patch", self._item_url(bookmark_id), {"note": 123})
        self.assertEqual(numeric.status_code, 200, payload(numeric))
        self.assertEqual(payload(numeric)["note"], "123")

        boolean = self._json("patch", self._item_url(bookmark_id), {"note": True})
        self.assertEqual(boolean.status_code, 400, payload(boolean))
        self.assertEqual(payload(boolean)["errors"], {"note": ["Not a valid string."]})

        listed = self._json("patch", self._item_url(bookmark_id), {"note": ["x"]})
        self.assertEqual(listed.status_code, 400, payload(listed))
        self.assertEqual(payload(listed)["errors"], {"note": ["Not a valid string."]})

    def test_folder_clearing_spellings(self) -> None:
        bookmark_id = self._bookmark()
        folder = LibraryFolder.objects.create(user=self.owner, name="Favs")
        self._json("patch", self._item_url(bookmark_id), {"folder": str(folder.id)})
        for clearing in (None, "", "null"):
            cleared = self._json(
                "patch", self._item_url(bookmark_id), {"folder": clearing}
            )
            self.assertEqual(cleared.status_code, 200, payload(cleared))
            self.assertIsNone(payload(cleared)["folder"])
            self._json("patch", self._item_url(bookmark_id), {"folder": str(folder.id)})

        bad = self._json("patch", self._item_url(bookmark_id), {"folder": "nope"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(
            payload(bad)["errors"], {"folder": ["folder must be a folder id or null."]}
        )

    def test_unknown_bookmark_wins_over_invalid_body(self) -> None:
        url = self._item_url(str(uuid.uuid4()))
        response = self._json("patch", url, {"folder": "not-a-uuid"})
        self.assertEqual(response.status_code, 404, payload(response))
        non_object = self._json("patch", url, [1, 2])
        self.assertEqual(non_object.status_code, 404, payload(non_object))

    def test_non_object_body_exact_body(self) -> None:
        bookmark_id = self._bookmark()
        response = self._json("put", self._item_url(bookmark_id), [1, 2])
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "Invalid data. Expected a dictionary, but got list.",
                "code": "invalid",
            },
        )

    def test_other_users_item_is_404(self) -> None:
        bookmark = NovelBookmark.objects.create(user=self.other, novel=self.novel)
        response = self._json("patch", self._item_url(str(bookmark.id)), {"note": "x"})
        self.assertEqual(response.status_code, 404, payload(response))


class ReorderContractTests(LibraryContractBase):
    def test_non_list_bodies_exact(self) -> None:
        bookmark_id = self._bookmark()
        as_dict = self._json("post", REORDER_URL, {"id": bookmark_id, "position": 0})
        self.assertEqual(as_dict.status_code, 400, payload(as_dict))
        self.assertEqual(
            payload(as_dict)["detail"],
            'Expected a list of items but got type "dict".',
        )

        as_null = self._json("post", REORDER_URL, None)
        self.assertEqual(as_null.status_code, 400, payload(as_null))
        self.assertEqual(payload(as_null)["detail"], "No data provided")

        # An empty JSON body parses as {} (DRF's JSON parser result);
        # an absent multipart body took DRF's form parser to [] (204)
        # but is a JSON parse error under Ninja -- pinned difference.
        absent = self.client.post(REORDER_URL)
        self.assertEqual(absent.status_code, 400, payload(absent))
        blank_json = self.client.post(
            REORDER_URL, data=b"", content_type="application/json"
        )
        self.assertEqual(blank_json.status_code, 400, payload(blank_json))
        self.assertEqual(
            payload(blank_json)["detail"],
            'Expected a list of items but got type "dict".',
        )
        explicit_empty = self._json("post", REORDER_URL, {})
        self.assertEqual(explicit_empty.status_code, 400, payload(explicit_empty))
        self.assertEqual(
            payload(explicit_empty)["detail"],
            'Expected a list of items but got type "dict".',
        )

    def test_per_item_errors_keyed_by_index(self) -> None:
        bookmark_id = self._bookmark()
        cases = [
            (
                [{"id": bookmark_id}],
                {"0.position": ["This field is required."]},
            ),
            (
                [{"position": 0}],
                {"0.id": ["This field is required."]},
            ),
            (
                [{"id": None, "position": 0}],
                {"0.id": ["This field may not be null."]},
            ),
            (
                [{"id": "nope", "position": 0}],
                {"0.id": ["Must be a valid UUID."]},
            ),
            (
                [{"id": bookmark_id, "position": -1}],
                {"0.position": ["Ensure this value is greater than or equal to 0."]},
            ),
            (
                [{"id": bookmark_id, "position": 2147483648}],
                {
                    "0.position": [
                        "Ensure this value is less than or equal to 2147483647."
                    ]
                },
            ),
            (
                [{"id": bookmark_id, "position": "x"}],
                {"0.position": ["A valid integer is required."]},
            ),
            (
                ["not-an-object"],
                {
                    "0.non_field_errors": [
                        "Invalid data. Expected a dictionary, but got str."
                    ]
                },
            ),
        ]
        for body, errors in cases:
            with self.subTest(body=body):
                response = self._json("post", REORDER_URL, body)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response)["errors"], errors)

    def test_duplicate_and_foreign_ids_exact(self) -> None:
        bookmark_id = self._bookmark()
        duplicate = self._json(
            "post",
            REORDER_URL,
            [
                {"id": bookmark_id, "position": 0},
                {"id": bookmark_id, "position": 1},
            ],
        )
        self.assertEqual(duplicate.status_code, 400, payload(duplicate))
        self.assertEqual(
            payload(duplicate)["detail"],
            "Unknown or duplicate bookmark id in reorder.",
        )

        foreign = NovelBookmark.objects.create(user=self.other, novel=self.second)
        foreign_response = self._json(
            "post", REORDER_URL, [{"id": str(foreign.id), "position": 0}]
        )
        self.assertEqual(foreign_response.status_code, 400, payload(foreign_response))
        self.assertEqual(
            payload(foreign_response)["detail"],
            "Unknown or duplicate bookmark id in reorder.",
        )

    def test_empty_list_and_string_positions(self) -> None:
        self.assertEqual(self._json("post", REORDER_URL, []).status_code, 204)
        bookmark_id = self._bookmark()
        response = self._json(
            "post", REORDER_URL, [{"id": bookmark_id, "position": "0"}]
        )
        self.assertEqual(response.status_code, 204, payload(response))
        at_cap = self._json(
            "post", REORDER_URL, [{"id": bookmark_id, "position": 2147483647}]
        )
        self.assertEqual(at_cap.status_code, 204, payload(at_cap))


class ReaderSettingsContractTests(LibraryContractBase):
    def _slot(self, slot: str = "desktop") -> str:
        return READER_SLOT_URL.format(slot=slot)

    def _put_slot(self, body: Any, slot: str = "desktop", **kwargs: Any) -> Any:
        return self._json("put", self._slot(slot), body, **kwargs)

    def test_unknown_slot_404_exact_and_wins_over_body(self) -> None:
        get_response = self.client.get(self._slot("tablet"))
        self.assertEqual(get_response.status_code, 404)
        self.assertEqual(
            payload(get_response),
            {"detail": "Unknown device type.", "code": "not_found"},
        )
        put_response = self._put_slot({"data": ["x"]}, slot="tablet")
        self.assertEqual(put_response.status_code, 404, payload(put_response))
        self.assertEqual(payload(put_response)["detail"], "Unknown device type.")

    def test_unsaved_known_slot_get_is_404(self) -> None:
        response = self.client.get(self._slot("desktop"))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(payload(response)["code"], "not_found")

    def test_validation_exact_bodies(self) -> None:
        cases = [
            (
                {"schema_version": 1, "base_revision": None},
                {"data": ["This field is required."]},
            ),
            (
                {"data": None, "schema_version": 1, "base_revision": None},
                {"data": ["This field may not be null."]},
            ),
            (
                {"data": ["x"], "schema_version": 1, "base_revision": None},
                {"data": ["Expected an object."]},
            ),
            (
                {"data": {}, "base_revision": None},
                {"schema_version": ["This field is required."]},
            ),
            (
                {"data": {}, "schema_version": 0, "base_revision": None},
                {
                    "schema_version": [
                        "Ensure this value is greater than or equal to 1."
                    ]
                },
            ),
            (
                {"data": {}, "schema_version": 2147483648, "base_revision": None},
                {
                    "schema_version": [
                        "Ensure this value is less than or equal to 2147483647."
                    ]
                },
            ),
            (
                {"data": {}, "schema_version": "x", "base_revision": None},
                {"schema_version": ["A valid integer is required."]},
            ),
            (
                {"data": {}, "schema_version": 1},
                {"base_revision": ["This field is required."]},
            ),
            (
                {"data": {}, "schema_version": 1, "base_revision": 0},
                {"base_revision": ["Ensure this value is greater than or equal to 1."]},
            ),
        ]
        for body, errors in cases:
            with self.subTest(body=body):
                response = self._put_slot(body)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response)["errors"], errors)

    def test_non_object_and_absent_bodies(self) -> None:
        listed = self._put_slot([1, 2])
        self.assertEqual(listed.status_code, 400, payload(listed))
        self.assertEqual(
            payload(listed),
            {
                "detail": "Invalid data. Expected a dictionary, but got list.",
                "code": "invalid",
            },
        )
        absent = self.client.put(self._slot())
        self.assertEqual(absent.status_code, 400, payload(absent))
        self.assertEqual(
            payload(absent)["errors"],
            {
                "data": ["This field is required."],
                "schema_version": ["This field is required."],
                "base_revision": ["This field is required."],
            },
        )

    def test_invalid_data_content_exact_bodies(self) -> None:
        cases = [
            (
                {"theme": "da\x00rk"},
                "Null characters are not allowed.",
            ),
            (
                {"bad\x00key": 1},
                "Null characters are not allowed.",
            ),
            (
                {"nested": [{"deep": "a\x00b"}]},
                "Null characters are not allowed.",
            ),
            (
                {"theme": "bad\ud800x"},
                "Surrogate characters are not allowed: U+D800.",
            ),
            (
                {"bad\udfffkey": 1},
                "Surrogate characters are not allowed: U+DFFF.",
            ),
            (
                {"volume": float("nan")},
                "Invalid JSON number.",
            ),
            (
                {"levels": [1, float("inf")]},
                "Invalid JSON number.",
            ),
            (
                {"levels": {"deep": float("-inf")}},
                "Invalid JSON number.",
            ),
        ]
        for data, message in cases:
            with self.subTest(data=data):
                response = self._put_slot(
                    {"data": data, "schema_version": 1, "base_revision": None}
                )
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": message,
                        "code": "invalid",
                        "errors": {"data": [message]},
                    },
                )

    def test_schema_version_at_cap_is_accepted(self) -> None:
        response = self._put_slot(
            {"data": {}, "schema_version": 2147483647, "base_revision": None}
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["schema_version"], 2147483647)

    def test_too_large_settings_exact(self) -> None:
        response = self._put_slot(
            {
                "data": {"text": "x" * (32 * 1024)},
                "schema_version": 1,
                "base_revision": None,
            }
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response)["errors"], {"data": ["Settings are too large."]}
        )

    def test_frontend_put_replay_with_token(self) -> None:
        self.client.logout()
        response = self._put_slot(
            {
                "data": {"fontSize": 20, "theme": "dark"},
                "schema_version": 1,
                "base_revision": None,
            },
            HTTP_AUTHORIZATION=f"Token {self.token.key}",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(body["slot"], "desktop")
        self.assertEqual(body["data"], {"fontSize": 20, "theme": "dark"})
        self.assertEqual(body["schema_version"], 1)
        self.assertEqual(body["revision"], 1)
        self.assertIn("updated_at", body)


class ReadingHistoryContractTests(LibraryContractBase):
    def test_list_item_shape_and_bad_pagination(self) -> None:
        self._bookmark()
        source = NovelFromSource.objects.get(novel=self.novel)
        source.source_slug = "source-a"
        source.save(update_fields=["source_slug"])
        Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://source/1",
            title="Chapter 1",
            has_content=True,
        )
        created = self.client.post(
            POSITION_URL.format(
                novel=self.novel.slug,
                source=NovelFromSource.objects.get(novel=self.novel).source_slug,
                chapter=1,
            ),
            data=json.dumps({"progress": 0.5}),
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 200, payload(created))

        response = self.client.get(HISTORY_URL + "?page_size=24")
        self.assertEqual(response.status_code, 200, payload(response))
        item = payload(response)["results"][0]
        self.assertEqual(item["kind"], "read")
        self.assertEqual(item["slug"], self.novel.slug)
        self.assertIn("at", item)
        self.assertEqual(
            set(item),
            {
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
                "kind",
                "at",
            },
        )

        for query in ("?page=0", "?page_size=51", "?page_size=abc"):
            bad = self.client.get(HISTORY_URL + query)
            self.assertEqual(bad.status_code, 400, (query, payload(bad)))

    def test_delete_malformed_id_is_json_404(self) -> None:
        response = self.client.delete("/users/reading-history/not-a-uuid/delete/")
        self.assertEqual(response.status_code, 404, response.content)

    def test_unknown_history_delete_exact(self) -> None:
        response = self.client.delete(_delete_history_url(uuid.uuid4()))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {"detail": "Reading history entry not found", "code": "not_found"},
        )


class ReadingPositionContractTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(
            username="posreader", email="pos@example.com", password="pw12345!"
        )
        self.novel, sources = make_novel_with_sources(
            self,
            chapters_by_source={
                "source-a": {1: True, 2: False},
            },
        )
        self.source = sources["source-a"]
        chapter = Chapter.objects.get(novel_from_source=self.source, chapter_id=1)
        self.assertTrue(chapter.has_content)
        self.url = POSITION_URL.format(
            novel=self.novel.slug, source="source-a", chapter=1
        )
        self.client.force_login(self.user)

    def _post(self, body: Any, url: str | None = None) -> Any:
        return self.client.post(
            url or self.url, data=json.dumps(body), content_type="application/json"
        )

    def test_progress_validation_exact_bodies(self) -> None:
        cases = [
            ({}, {"progress": ["This field is required."]}),
            ({"progress": None}, {"progress": ["This field may not be null."]}),
            ({"progress": "0.5"}, {"progress": ["A valid number is required."]}),
            ({"progress": True}, {"progress": ["A valid number is required."]}),
            ({"progress": [0.5]}, {"progress": ["A valid number is required."]}),
            (
                {"progress": 1.7},
                {"progress": ["Ensure this value is less than or equal to 1."]},
            ),
            (
                {"progress": -0.3},
                {"progress": ["Ensure this value is greater than or equal to 0."]},
            ),
        ]
        for body, errors in cases:
            with self.subTest(body=body):
                response = self._post(body)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response)["errors"], errors)

    def test_non_object_and_absent_bodies(self) -> None:
        listed = self._post([0.5])
        self.assertEqual(listed.status_code, 400, payload(listed))
        self.assertEqual(
            payload(listed),
            {
                "detail": "Invalid data. Expected a dictionary, but got list.",
                "code": "invalid",
            },
        )
        absent = self.client.post(self.url, data=b"", content_type="application/json")
        self.assertEqual(absent.status_code, 400, payload(absent))
        self.assertEqual(
            payload(absent)["errors"],
            {"progress": ["This field is required."]},
        )

    def test_body_validation_precedes_novel_lookup(self) -> None:
        url = POSITION_URL.format(novel="no-such", source="source-a", chapter=1)
        response = self._post({"progress": "0.5"}, url=url)
        self.assertEqual(response.status_code, 400, payload(response))

    def test_unknown_novel_source_chapter_are_404(self) -> None:
        for url in (
            POSITION_URL.format(novel="no-such", source="source-a", chapter=1),
            POSITION_URL.format(novel=self.novel.slug, source="no-such", chapter=1),
            POSITION_URL.format(novel=self.novel.slug, source="source-a", chapter=99),
        ):
            response = self._post({"progress": 0.5}, url=url)
            self.assertEqual(response.status_code, 404, (url, payload(response)))

    def test_int_progress_replay_and_detail_shape(self) -> None:
        response = self._post({"progress": 1})
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(body["position"], 1)
        self.assertEqual(body["novel_slug"], self.novel.slug)
        self.assertEqual(body["source_slug"], "source-a")
        self.assertEqual(
            set(body),
            {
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
            },
        )

    def test_malformed_chapter_number_is_404(self) -> None:
        url = POSITION_URL.format(
            novel=self.novel.slug, source="source-a", chapter="abc"
        )
        response = self._post({"progress": 0.5}, url=url)
        self.assertEqual(response.status_code, 404)


class LibraryKeyOrderTests(LibraryContractBase):
    """JSON key order stays byte-identical to DRF's, nested objects included."""

    def test_nested_key_order_matches_drf(self) -> None:
        source = NovelFromSource.objects.get(novel=self.novel)
        source.source_slug = "source-a"
        source.save(update_fields=["source_slug"])
        Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://source/1",
            title="Chapter 1",
            has_content=True,
        )
        chapter_two = Chapter.objects.create(
            novel_from_source=source,
            chapter_id=2,
            url="http://source/2",
            title="Chapter 2",
            has_content=True,
        )
        source.latest_available_chapter = chapter_two
        source.save(update_fields=["latest_available_chapter"])
        self._bookmark()
        position_response = self.client.post(
            POSITION_URL.format(novel=self.novel.slug, source="source-a", chapter=1),
            data=json.dumps({"progress": 0.5}),
            content_type="application/json",
        )
        self.assertEqual(position_response.status_code, 200, payload(position_response))

        request = RequestFactory().get("/")
        request.user = self.owner
        context = {"request": request}

        # Position detail, against the DRF detail serializer for the same row.
        history = (
            ReadingHistory.objects.select_related(
                "novel",
                "source__external_source",
                "source__latest_available_chapter",
                "current_chapter",
            )
            .filter(user=self.owner, novel=self.novel)
            .first()
        )
        self.assertIsNotNone(history)
        assert history is not None
        expected_position = drf_json(
            ReadingHistorySerializer(history, profile="detail", context=context).data
        )
        assert_same_json(self, payload(position_response), expected_position)

        # Library card, against the DRF library profile for the same novel
        # (fetched and attached exactly as the router fetches it).
        bookmark = NovelBookmark.objects.get(user=self.owner, novel=self.novel)
        card_novel = novel_queryset(
            Novel.objects.filter(pk=self.novel.pk), self.owner, profile="library"
        ).first()
        self.assertIsNotNone(card_novel)
        assert card_novel is not None
        cast(Any, card_novel).library_bookmark = bookmark
        cast(Any, card_novel).user_bookmarks = [True]
        expected_card = drf_json(
            NovelSerializer(
                card_novel,
                profile="library",
                context={**context, "show_notes": True, "show_ratings": True},
            ).data
        )
        library_response = self.client.get(LIBRARY_URL)
        self.assertEqual(library_response.status_code, 200, payload(library_response))
        assert_same_json(self, payload(library_response)["results"][0], expected_card)

        # History item, against the DRF list serializer for the same row.
        expected_item = drf_json(
            ReadingHistoryListItemSerializer(
                history_queryset(self.owner).first(), context=context
            ).data
        )
        history_response = self.client.get(HISTORY_URL)
        self.assertEqual(history_response.status_code, 200, payload(history_response))
        assert_same_json(self, payload(history_response)["results"][0], expected_item)
