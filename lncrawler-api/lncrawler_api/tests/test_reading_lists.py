"""Reading-list endpoints: characterization tests.

Pins the exact status-code + body behaviour of every reading-lists
operation (success payloads incl. key order, validation texts, auth
and role matrix, pagination edges) plus replays of the exact payload
shapes the frontend sends (blank description/note strings, omitted
optional fields, the top-level reorder array). Pinned to the published API;
the Django Ninja port must keep them green.
"""

import json
import uuid
from typing import Any

from django.test import Client, TestCase

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.models import (
    Novel,
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.tests.helpers import make_novel, payload

CARD_KEYS = [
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
]
DETAIL_KEYS = [
    "id",
    "title",
    "description",
    "is_public",
    "user",
    "user_role",
    "collaborators",
    "items",
    "created_at",
    "updated_at",
]
ITEM_KEYS = ["id", "novel", "note", "position", "added_at"]
PREVIEW_ITEM_KEYS = ["id", "novel", "note", "position", "added_at"]
COLLABORATOR_KEYS = ["id", "user", "role", "created_at"]
USER_COMPACT_KEYS = ["id", "username", "profile_pic"]
NOVEL_CARD_KEYS = [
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
]


def _err(
    detail: str, code: str = "invalid", errors: dict[str, Any] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"detail": detail, "code": code}
    if errors is not None:
        body["errors"] = errors
    return body


PERMISSION_DENIED = "permission_denied"


class ReadingListEndpointTests(TestCase):
    def setUp(self) -> None:
        self.client = Client()
        self.owner = CustomUser.objects.create_user(
            username="rl-owner", email="owner@example.com", password="pw12345!"
        )
        self.editor = CustomUser.objects.create_user(
            username="rl-editor", email="editor@example.com", password="pw12345!"
        )
        self.reader = CustomUser.objects.create_user(
            username="rl-reader", email="reader@example.com", password="pw12345!"
        )
        self.stranger = CustomUser.objects.create_user(
            username="rl-stranger", email="stranger@example.com", password="pw12345!"
        )
        self.novel = make_novel(title="Alpha Story", slug="alpha-story")
        self.second = make_novel(title="Beta Story", slug="beta-story")
        self.third = make_novel(title="Gamma Story", slug="gamma-story")

        self.public_list = ReadingList.objects.create(
            title="Public Picks",
            description="Open shelf",
            user=self.owner,
            is_public=True,
        )
        self.item0 = ReadingListItem.objects.create(
            reading_list=self.public_list, novel=self.novel, position=0, note="first"
        )
        self.item1 = ReadingListItem.objects.create(
            reading_list=self.public_list, novel=self.second, position=1
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.public_list, user=self.editor, role="editor"
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.public_list, user=self.reader, role="reader"
        )

        self.private_list = ReadingList.objects.create(
            title="Private Picks",
            description=None,
            user=self.owner,
            is_public=False,
        )
        self.private_item = ReadingListItem.objects.create(
            reading_list=self.private_list, novel=self.third, position=0
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.private_list, user=self.editor, role="editor"
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.private_list, user=self.reader, role="reader"
        )

    # -- request helpers (token auth, literal header) ---------------------

    def _headers(self, user: CustomUser | None) -> dict[str, Any]:
        if user is None:
            return {}
        token, _created = ApiToken.objects.get_or_create(user=user)
        key = token.key
        return {"HTTP_AUTHORIZATION": f"Token {key}"}

    def _get(self, url: str, user: CustomUser | None = None) -> Any:
        return self.client.get(url, **self._headers(user))

    def _send(self, method: str, url: str, body: Any, user: CustomUser | None) -> Any:
        func = getattr(self.client, method)
        return func(
            url,
            data=json.dumps(body),
            content_type="application/json",
            **self._headers(user),
        )

    def _post(self, url: str, body: Any, user: CustomUser | None = None) -> Any:
        return self._send("post", url, body, user)

    def _put(self, url: str, body: Any, user: CustomUser | None = None) -> Any:
        return self._send("put", url, body, user)

    def _delete(self, url: str, user: CustomUser | None = None) -> Any:
        return self.client.delete(url, **self._headers(user))

    def _raw_post(self, url: str, raw: bytes, user: CustomUser | None) -> Any:
        return self.client.post(
            url, data=raw, content_type="application/json", **self._headers(user)
        )

    # -- url builders ------------------------------------------------------

    def _list_url(self, list_id: Any = None) -> str:
        suffix = f"{list_id}/" if list_id is not None else ""
        return f"/reading-lists/{suffix}"

    def _action_url(self, list_id: Any, action: str) -> str:
        return f"/reading-lists/{list_id}/{action}/"

    # -- list all public ---------------------------------------------------

    def test_list_all_anonymous_shows_only_public_cards_in_order(self) -> None:
        response = self._get("/reading-lists/")
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertIsNone(body["next"])
        self.assertIsNone(body["previous"])
        card = body["results"][0]
        self.assertEqual(list(card.keys()), CARD_KEYS)
        self.assertEqual(card["id"], str(self.public_list.id))
        self.assertEqual(card["title"], "Public Picks")
        self.assertEqual(card["description"], "Open shelf")
        self.assertTrue(card["is_public"])
        self.assertEqual(list(card["user"].keys()), USER_COMPACT_KEYS)
        self.assertEqual(card["user"]["username"], "rl-owner")
        self.assertIsNone(card["user_role"])
        self.assertEqual(card["items_count"], 2)
        self.assertEqual(card["items_ids"], [str(self.novel.id), str(self.second.id)])
        first = card["first_item"]
        self.assertEqual(list(first.keys()), PREVIEW_ITEM_KEYS)
        self.assertEqual(first["id"], str(self.item0.id))
        self.assertEqual(first["note"], "first")
        self.assertEqual(first["position"], 0)
        self.assertEqual(
            list(first["novel"].keys()), ["id", "suggested_source", "is_adult"]
        )
        source = first["novel"]["suggested_source"]
        self.assertEqual(list(source.keys()), ["id", "title", "cover_min_url"])
        self.assertEqual(source["title"], "Alpha Story")
        collaborators = card["collaborators"]
        self.assertEqual([c["role"] for c in collaborators], ["editor", "reader"])
        self.assertEqual(list(collaborators[0].keys()), COLLABORATOR_KEYS)
        self.assertEqual(list(collaborators[0]["user"].keys()), USER_COMPACT_KEYS)

    def test_list_all_user_role_for_owner_and_editor(self) -> None:
        body = payload(self._get("/reading-lists/", self.owner))
        self.assertEqual(body["results"][0]["user_role"], "owner")
        body = payload(self._get("/reading-lists/", self.editor))
        self.assertEqual(body["results"][0]["user_role"], "editor")

    def test_list_all_search_title_description_blank_and_repeated(self) -> None:
        # Frontend sends search omitted or blank; whitespace is not trimmed.
        for url in ("/reading-lists/?search=", "/reading-lists/?search=public"):
            response = self._get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertEqual(payload(response)["count"], 1, url)
        response = self._get("/reading-lists/?search=SHELF")
        self.assertEqual(payload(response)["count"], 1)
        response = self._get("/reading-lists/?search=nomatch")
        self.assertEqual(payload(response)["count"], 0)
        self.assertEqual(payload(response)["results"], [])
        # Repeated params: the last value wins (QueryDict.get).
        response = self._get("/reading-lists/?search=nomatch&search=public")
        self.assertEqual(payload(response)["count"], 1)
        response = self._get("/reading-lists/?search=public&search=nomatch")
        self.assertEqual(payload(response)["count"], 0)

    def test_list_all_search_rejects_a_null_character(self) -> None:
        # The published API refuses NUL here, as on every other text parameter.
        response = self._get("/reading-lists/?search=a%00b")
        self.assertEqual(response.status_code, 400)
        message = "Null characters are not allowed."
        self.assertEqual(
            payload(response),
            _err(message, errors={"search": [message]}),
        )

    def test_list_all_pagination_validation(self) -> None:
        cases = [
            (
                "/reading-lists/?page=abc",
                _err(
                    "Must be a positive integer.",
                    errors={"page": ["Must be a positive integer."]},
                ),
            ),
            (
                "/reading-lists/?page=0",
                _err(
                    "Must be a positive integer.",
                    errors={"page": ["Must be a positive integer."]},
                ),
            ),
            (
                "/reading-lists/?page_size=abc",
                _err(
                    "Must be a positive integer.",
                    errors={"page_size": ["Must be a positive integer."]},
                ),
            ),
            (
                "/reading-lists/?page_size=0",
                _err(
                    "Must be a positive integer.",
                    errors={"page_size": ["Must be a positive integer."]},
                ),
            ),
            (
                "/reading-lists/?page_size=101",
                _err(
                    "Must be at most 100.",
                    errors={"page_size": ["Must be at most 100."]},
                ),
            ),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                response = self._get(url)
                self.assertEqual(response.status_code, 400, url)
                self.assertEqual(payload(response), expected, url)
        past = self._get("/reading-lists/?page=2")
        self.assertEqual(past.status_code, 404)
        self.assertEqual(payload(past), _err("Invalid page.", "not_found"))

    def test_list_all_invalid_token_is_401(self) -> None:
        response = self.client.get(
            "/reading-lists/", HTTP_AUTHORIZATION="Token deadbeef"
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            payload(response),
            _err(
                "Invalid token.",
                "authentication_failed",
            ),
        )
        self.assertEqual(response.headers.get("WWW-Authenticate"), "Token")

    # -- user lists ---------------------------------------------------------

    def test_user_lists_roles_and_auth(self) -> None:
        anon = self._get("/users/reading-lists/")
        self.assertEqual(anon.status_code, 401)
        self.assertEqual(
            payload(anon),
            _err("Authentication credentials were not provided.", "not_authenticated"),
        )

        owner_body = payload(
            self._get("/users/reading-lists/?page=1&page_size=20", self.owner)
        )
        self.assertEqual(
            {r["id"] for r in owner_body["results"]},
            {str(self.public_list.id), str(self.private_list.id)},
        )
        editor_body = payload(self._get("/users/reading-lists/", self.editor))
        self.assertEqual(
            {r["id"] for r in editor_body["results"]},
            {str(self.public_list.id), str(self.private_list.id)},
        )
        reader_body = payload(self._get("/users/reading-lists/", self.reader))
        roles = {r["id"]: r["user_role"] for r in reader_body["results"]}
        self.assertEqual(roles[str(self.private_list.id)], "reader")
        stranger_body = payload(self._get("/users/reading-lists/", self.stranger))
        self.assertEqual(stranger_body["results"], [])
        self.assertEqual(stranger_body["count"], 0)

    def test_user_lists_pagination_validation(self) -> None:
        response = self._get("/users/reading-lists/?page_size=101", self.owner)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _err(
                "Must be at most 100.", errors={"page_size": ["Must be at most 100."]}
            ),
        )

    # -- detail -------------------------------------------------------------

    def test_detail_populated_shape_and_key_order(self) -> None:
        response = self._get(self._list_url(self.public_list.id))
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(list(body.keys()), DETAIL_KEYS)
        self.assertIsNone(body["user_role"])
        self.assertEqual(
            [i["id"] for i in body["items"]], [str(self.item0.id), str(self.item1.id)]
        )
        item = body["items"][0]
        self.assertEqual(list(item.keys()), ITEM_KEYS)
        self.assertEqual(list(item["novel"].keys()), NOVEL_CARD_KEYS)
        self.assertEqual(item["novel"]["slug"], "alpha-story")
        self.assertEqual(item["note"], "first")
        self.assertEqual(item["position"], 0)
        self.assertIsNone(body["items"][1]["note"])
        self.assertEqual(
            [c["user"]["username"] for c in body["collaborators"]],
            ["rl-editor", "rl-reader"],
        )

    def test_detail_visibility_matrix(self) -> None:
        url = self._list_url(self.private_list.id)
        for user in (None, self.stranger):
            response = self._get(url, user)
            self.assertEqual(response.status_code, 403, user)
            self.assertEqual(
                payload(response),
                _err("You do not have access to this reading list.", PERMISSION_DENIED),
            )
        for user, role in (
            (self.owner, "owner"),
            (self.editor, "editor"),
            (self.reader, "reader"),
        ):
            response = self._get(url, user)
            self.assertEqual(response.status_code, 200, user)
            self.assertEqual(payload(response)["user_role"], role)

    def test_detail_unknown_and_malformed_ids_are_404(self) -> None:
        missing = self._get(self._list_url(uuid.uuid4()))
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(
            payload(missing),
            _err("No ReadingList matches the given query.", "not_found"),
        )
        malformed = self._get("/reading-lists/not-a-uuid/")
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(payload(malformed)["code"], "not_found")

    # -- create -------------------------------------------------------------

    def test_create_frontend_shapes(self) -> None:
        # ReadingListsPage always sends description (blank) + is_public.
        response = self._post(
            "/reading-lists/create/",
            {"title": "Fresh", "description": "", "is_public": False},
            self.owner,
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(list(body.keys()), CARD_KEYS)
        self.assertEqual(body["description"], "")
        self.assertFalse(body["is_public"])
        self.assertEqual(body["user_role"], "owner")
        self.assertEqual(body["items_count"], 0)
        self.assertIsNone(body["first_item"])
        self.assertEqual(body["items_ids"], [])
        self.assertEqual(body["collaborators"], [])

        # AddToListDialog sends only title + is_public.
        response = self._post(
            "/reading-lists/create/", {"title": "Bare", "is_public": True}, self.owner
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertIsNone(payload(response)["description"])

        # No is_public -> model default True.
        response = self._post(
            "/reading-lists/create/", {"title": "Defaulted"}, self.owner
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(payload(response)["is_public"])

    def test_create_auth(self) -> None:
        self.assertEqual(
            self._post("/reading-lists/create/", {"title": "X"}).status_code, 401
        )

    def test_create_validation_texts(self) -> None:
        cases: list[tuple[Any, dict[str, Any]]] = [
            (
                {},
                _err(
                    "This field is required.",
                    errors={"title": ["This field is required."]},
                ),
            ),
            (
                {"title": ""},
                _err(
                    "This field may not be blank.",
                    errors={"title": ["This field may not be blank."]},
                ),
            ),
            (
                {"title": "   "},
                _err(
                    "This field may not be blank.",
                    errors={"title": ["This field may not be blank."]},
                ),
            ),
            (
                {"title": None},
                _err(
                    "This field may not be null.",
                    errors={"title": ["This field may not be null."]},
                ),
            ),
            (
                {"title": "x" * 256},
                _err(
                    "Ensure this field has no more than 255 characters.",
                    errors={
                        "title": ["Ensure this field has no more than 255 characters."]
                    },
                ),
            ),
            (
                {"title": "a\x00b"},
                _err(
                    "Null characters are not allowed.",
                    errors={"title": ["Null characters are not allowed."]},
                ),
            ),
            (
                {"title": True},
                _err("Not a valid string.", errors={"title": ["Not a valid string."]}),
            ),
            (
                {"title": "Ok", "is_public": "not-a-bool"},
                _err(
                    "Must be a valid boolean.",
                    errors={"is_public": ["Must be a valid boolean."]},
                ),
            ),
            (
                {"title": "Ok", "is_public": None},
                _err(
                    "This field may not be null.",
                    errors={"is_public": ["This field may not be null."]},
                ),
            ),
        ]
        for body, expected in cases:
            with self.subTest(body=repr(body)[:60]):
                response = self._post("/reading-lists/create/", body, self.owner)
                self.assertEqual(response.status_code, 400, body)
                self.assertEqual(payload(response), expected, body)

    def test_create_coercions(self) -> None:
        response = self._post("/reading-lists/create/", {"title": 123}, self.owner)
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["title"], "123")
        response = self._post(
            "/reading-lists/create/",
            {
                "title": "  Padded  ",
                "description": "  spaced desc  ",
                "is_public": "false",
            },
            self.owner,
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(body["title"], "Padded")
        self.assertEqual(body["description"], "spaced desc")
        self.assertFalse(body["is_public"])
        # Read-only / unknown fields are ignored.
        response = self._post(
            "/reading-lists/create/",
            {"title": "Extras", "id": str(uuid.uuid4()), "user": 999, "unknown": 1},
            self.owner,
        )
        self.assertEqual(response.status_code, 201, payload(response))

    def test_create_non_object_and_malformed_bodies(self) -> None:
        url = "/reading-lists/create/"
        cases = [
            (b"[]", "Invalid data. Expected a dictionary, but got list."),
            (b'"x"', "Invalid data. Expected a dictionary, but got str."),
            (b"123", "Invalid data. Expected a dictionary, but got int."),
            (b"true", "Invalid data. Expected a dictionary, but got bool."),
            (b"null", "No data provided"),
        ]
        for raw, detail in cases:
            with self.subTest(raw=raw):
                response = self._raw_post(url, raw, self.owner)
                self.assertEqual(response.status_code, 400, raw)
                self.assertEqual(payload(response), _err(detail), raw)
        malformed = self._raw_post(url, b"{not json", self.owner)
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(payload(malformed)["code"], "parse_error")
        self.assertTrue(payload(malformed)["detail"].startswith("JSON parse error - "))

    # -- update -------------------------------------------------------------

    def test_update_matrix_and_frontend_shapes(self) -> None:
        url = self._action_url(self.private_list.id, "update")
        # Editor sends title+description (blank), no is_public.
        response = self._put(url, {"title": "Renamed", "description": ""}, self.editor)
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(list(body.keys()), CARD_KEYS)
        self.assertEqual(body["title"], "Renamed")
        self.assertEqual(body["description"], "")
        self.assertFalse(body["is_public"])

        # Editor may not change visibility.
        response = self._put(url, {"is_public": True}, self.editor)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            payload(response),
            _err("Only the owner can change a list's visibility.", PERMISSION_DENIED),
        )
        self.private_list.refresh_from_db()
        self.assertFalse(self.private_list.is_public)

        # Reader / stranger / anonymous.
        for user, status in ((self.reader, 403), (self.stranger, 403), (None, 401)):
            response = self._put(url, {"title": "Nope"}, user)
            self.assertEqual(response.status_code, status, user)
            if status == 403:
                self.assertEqual(
                    payload(response),
                    _err(
                        "You do not have permission to edit this reading list.",
                        PERMISSION_DENIED,
                    ),
                )

        # Owner empty partial is a no-op; description null is stored.
        response = self._put(url, {}, self.owner)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["title"], "Renamed")
        response = self._put(url, {"description": None, "is_public": True}, self.owner)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(payload(response)["description"])
        self.assertTrue(payload(response)["is_public"])

    def test_update_validation_and_404(self) -> None:
        url = self._action_url(self.public_list.id, "update")
        cases = [
            (
                {"title": ""},
                _err(
                    "This field may not be blank.",
                    errors={"title": ["This field may not be blank."]},
                ),
            ),
            (
                {"is_public": "not-a-bool"},
                _err(
                    "Must be a valid boolean.",
                    errors={"is_public": ["Must be a valid boolean."]},
                ),
            ),
            (
                {"title": None},
                _err(
                    "This field may not be null.",
                    errors={"title": ["This field may not be null."]},
                ),
            ),
        ]
        for body, expected in cases:
            response = self._put(url, body, self.owner)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(payload(response), expected, body)
        missing = self._put(
            self._action_url(uuid.uuid4(), "update"), {"title": "X"}, self.owner
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(
            payload(missing),
            _err("No ReadingList matches the given query.", "not_found"),
        )

    # -- delete list ----------------------------------------------------------

    def test_delete_list_matrix(self) -> None:
        url = self._action_url(self.private_list.id, "delete")
        self.assertEqual(self._delete(url).status_code, 401)
        for user in (self.editor, self.reader, self.stranger):
            response = self._delete(url, user)
            self.assertEqual(response.status_code, 403, user)
            self.assertEqual(
                payload(response),
                _err(
                    "You do not have permission to delete this reading list.",
                    PERMISSION_DENIED,
                ),
            )
        response = self._delete(url, self.owner)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(ReadingList.objects.filter(pk=self.private_list.id).exists())

    # -- add novel ------------------------------------------------------------

    def test_add_novel_positions_and_frontend_shape(self) -> None:
        url = self._action_url(self.public_list.id, "add-novel")
        # Frontend sends only novel_id.
        response = self._post(url, {"novel_id": str(self.third.id)}, self.owner)
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(list(body.keys()), ITEM_KEYS)
        self.assertEqual(body["position"], 2)
        self.assertIsNone(body["note"])
        self.assertEqual(list(body["novel"].keys()), NOVEL_CARD_KEYS)
        self.assertEqual(body["novel"]["slug"], "gamma-story")

        # Editor may add too; note blank string is kept.
        response = self._post(
            self._action_url(self.private_list.id, "add-novel"),
            {"novel_id": str(self.novel.id), "note": ""},
            self.editor,
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["note"], "")
        self.assertEqual(payload(response)["position"], 1)

        # Empty list starts at 0, and note is trimmed as the published API always did.
        empty = ReadingList.objects.create(title="Empty", user=self.owner)
        response = self._post(
            self._action_url(empty.id, "add-novel"),
            {"novel_id": str(self.novel.id), "note": "  hi  "},
            self.owner,
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["position"], 0)
        self.assertEqual(payload(response)["note"], "hi")

    def test_add_novel_validation_and_roles(self) -> None:
        url = self._action_url(self.public_list.id, "add-novel")
        duplicate = self._post(url, {"novel_id": str(self.novel.id)}, self.owner)
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(
            payload(duplicate),
            _err("This novel is already in the reading list."),
        )
        missing_novel = self._post(url, {"novel_id": str(uuid.uuid4())}, self.owner)
        self.assertEqual(missing_novel.status_code, 404)
        self.assertEqual(
            payload(missing_novel),
            _err("No Novel matches the given query.", "not_found"),
        )
        cases = [
            (
                {"novel_id": "not-a-uuid"},
                _err(
                    "Must be a valid UUID.",
                    errors={"novel_id": ["Must be a valid UUID."]},
                ),
            ),
            (
                {},
                _err(
                    "This field is required.",
                    errors={"novel_id": ["This field is required."]},
                ),
            ),
            (
                {"novel_id": None},
                _err(
                    "This field may not be null.",
                    errors={"novel_id": ["This field may not be null."]},
                ),
            ),
        ]
        for body, expected in cases:
            response = self._post(url, body, self.owner)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(payload(response), expected, body)
        self.assertEqual(
            self._post(url, {"novel_id": str(self.third.id)}, self.reader).status_code,
            403,
        )
        reader_body = payload(
            self._post(url, {"novel_id": str(self.third.id)}, self.reader)
        )
        self.assertEqual(
            reader_body,
            _err(
                "You do not have permission to modify this reading list.",
                PERMISSION_DENIED,
            ),
        )
        self.assertEqual(
            self._post(url, {"novel_id": str(self.third.id)}).status_code, 401
        )

    # -- update / remove item ---------------------------------------------------

    def test_update_item(self) -> None:
        url = f"/reading-lists/{self.public_list.id}/items/{self.item0.id}/update/"
        # Frontend sends only note (blank allowed).
        response = self._put(url, {"note": ""}, self.owner)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["note"], "")
        self.assertEqual(list(payload(response).keys()), ITEM_KEYS)
        self.assertEqual(list(payload(response)["novel"].keys()), NOVEL_CARD_KEYS)

        response = self._put(url, {"note": None, "position": 7}, self.owner)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(payload(response)["note"])
        self.assertEqual(payload(response)["position"], 7)

        response = self._put(url, {}, self.owner)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["position"], 7)

        # novel_id is ignored.
        response = self._put(
            url, {"novel_id": str(self.second.id), "note": "kept"}, self.owner
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["note"], "kept")
        self.item0.refresh_from_db()
        self.assertEqual(self.item0.novel_id, self.novel.id)

        cases = [
            (
                {"position": -1},
                _err(
                    "Ensure this value is greater than or equal to 0.",
                    errors={
                        "position": ["Ensure this value is greater than or equal to 0."]
                    },
                ),
            ),
            (
                {"position": "abc"},
                _err(
                    "A valid integer is required.",
                    errors={"position": ["A valid integer is required."]},
                ),
            ),
            (
                {"position": None},
                _err(
                    "This field may not be null.",
                    errors={"position": ["This field may not be null."]},
                ),
            ),
            (
                {"position": 2147483648},
                _err(
                    "Ensure this value is less than or equal to 2147483647.",
                    errors={
                        "position": [
                            "Ensure this value is less than or equal to 2147483647."
                        ]
                    },
                ),
            ),
        ]
        for body, expected in cases:
            response = self._put(url, body, self.owner)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(payload(response), expected, body)

        response = self._put(url, {"position": 2147483647}, self.owner)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["position"], 2147483647)

        self.assertEqual(self._put(url, {"note": "x"}, self.reader).status_code, 403)
        self.assertEqual(self._put(url, {"note": "x"}).status_code, 401)
        other_list_item = (
            f"/reading-lists/{self.private_list.id}/items/{self.item0.id}/update/"
        )
        self.assertEqual(
            self._put(other_list_item, {"note": "x"}, self.owner).status_code, 404
        )
        missing = f"/reading-lists/{self.public_list.id}/items/{uuid.uuid4()}/update/"
        missing_response = self._put(missing, {"note": "x"}, self.owner)
        self.assertEqual(missing_response.status_code, 404)
        self.assertEqual(
            payload(missing_response),
            _err("No ReadingListItem matches the given query.", "not_found"),
        )

    def test_remove_item_shifts_positions(self) -> None:
        third_item = ReadingListItem.objects.create(
            reading_list=self.public_list, novel=self.third, position=2
        )
        url = f"/reading-lists/{self.public_list.id}/items/{self.item0.id}/remove/"
        self.assertEqual(self._delete(url, self.reader).status_code, 403)
        self.assertEqual(self._delete(url).status_code, 401)
        response = self._delete(url, self.owner)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.item1.refresh_from_db()
        third_item.refresh_from_db()
        self.assertEqual((self.item1.position, third_item.position), (0, 1))
        self.assertFalse(ReadingListItem.objects.filter(pk=self.item0.id).exists())
        self.assertEqual(self._delete(url, self.owner).status_code, 404)

    # -- reorder ----------------------------------------------------------------

    def _reorder_url(self) -> str:
        return self._action_url(self.public_list.id, "reorder")

    def test_reorder_frontend_array_shape(self) -> None:
        # Frontend sends a top-level array of {id, position}.
        response = self._post(
            self._reorder_url(),
            [
                {"id": str(self.item1.id), "position": 0},
                {"id": str(self.item0.id), "position": 1},
            ],
            self.owner,
        )
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(list(body.keys()), DETAIL_KEYS)
        self.assertEqual(
            [i["id"] for i in body["items"]], [str(self.item1.id), str(self.item0.id)]
        )

    def test_reorder_non_list_bodies(self) -> None:
        cases = [
            (
                {"id": str(self.item0.id), "position": 0},
                'Expected a list of items but got type "dict".',
            ),
            ("x", 'Expected a list of items but got type "str".'),
            (123, 'Expected a list of items but got type "int".'),
            (None, "No data provided"),
            (True, 'Expected a list of items but got type "bool".'),
        ]
        for body, detail in cases:
            with self.subTest(body=body):
                response = self._post(self._reorder_url(), body, self.owner)
                self.assertEqual(response.status_code, 400, body)
                self.assertEqual(payload(response), _err(detail), body)
        # An empty body parses as {} (what clients already get).
        response = self._raw_post(self._reorder_url(), b"", self.owner)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _err('Expected a list of items but got type "dict".'),
        )

    def test_reorder_per_item_errors(self) -> None:
        response = self._post(
            self._reorder_url(),
            [
                {"id": str(self.item0.id), "position": -1},
                {"id": "not-a-uuid", "position": 0},
            ],
            self.owner,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _err(
                "Ensure this value is greater than or equal to 0.",
                errors={
                    "0.position": ["Ensure this value is greater than or equal to 0."],
                    "1.id": ["Must be a valid UUID."],
                },
            ),
        )
        response = self._post(
            self._reorder_url(),
            [{"id": str(self.item0.id), "position": 2147483648}],
            self.owner,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _err(
                "Ensure this value is less than or equal to 2147483647.",
                errors={
                    "0.position": [
                        "Ensure this value is less than or equal to 2147483647."
                    ]
                },
            ),
        )
        response = self._post(self._reorder_url(), [{}], self.owner)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _err(
                "This field is required.",
                errors={
                    "0.id": ["This field is required."],
                    "0.position": ["This field is required."],
                },
            ),
        )
        response = self._post(self._reorder_url(), ["x"], self.owner)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _err(
                "Invalid data. Expected a dictionary, but got str.",
                errors={
                    "0.non_field_errors": [
                        "Invalid data. Expected a dictionary, but got str."
                    ]
                },
            ),
        )
        response = self._post(
            self._reorder_url(),
            [{"id": None, "position": None}],
            self.owner,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"],
            {
                "0.id": ["This field may not be null."],
                "0.position": ["This field may not be null."],
            },
        )

    def test_reorder_plan_validation(self) -> None:
        url = self._reorder_url()
        distinct = (
            "Every entry must reference a distinct item of this list by a valid id."
        )
        cases = [
            (
                [
                    {"id": str(self.item0.id), "position": 0},
                    {"id": str(self.item0.id), "position": 1},
                ],
                distinct,
            ),
            (
                [
                    {"id": str(uuid.uuid4()), "position": 0},
                    {"id": str(self.item1.id), "position": 1},
                ],
                distinct,
            ),
            (
                [
                    {"id": str(self.item0.id), "position": 0},
                    {"id": str(self.item1.id), "position": 0},
                ],
                "Positions must be unique non-negative integers.",
            ),
            (
                [{"id": str(self.item0.id), "position": 0}],
                "Positions must be a complete permutation of 0..n-1.",
            ),
            ([], "Positions must be a complete permutation of 0..n-1."),
            (
                [
                    {"id": str(self.item0.id), "position": 0},
                    {"id": str(self.item1.id), "position": 2},
                ],
                "Positions must be a complete permutation of 0..n-1.",
            ),
            # 2147483647 passes field validation; the permutation rule
            # (not the field bound) rejects it for a two-item list.
            (
                [
                    {"id": str(self.item0.id), "position": 2147483647},
                    {"id": str(self.item1.id), "position": 1},
                ],
                "Positions must be a complete permutation of 0..n-1.",
            ),
        ]
        for body, detail in cases:
            with self.subTest(body=body):
                response = self._post(url, body, self.owner)
                self.assertEqual(response.status_code, 400, body)
                self.assertEqual(payload(response), _err(detail), body)
        # Empty array is a valid no-op permutation for an empty list.
        empty = ReadingList.objects.create(title="Empty RL", user=self.owner)
        response = self._post(self._action_url(empty.id, "reorder"), [], self.owner)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["items"], [])
        # Reader may not reorder.
        self.assertEqual(
            self._post(
                url,
                [
                    {"id": str(self.item0.id), "position": 0},
                    {"id": str(self.item1.id), "position": 1},
                ],
                self.reader,
            ).status_code,
            403,
        )

    # -- collaborators ------------------------------------------------------------

    def test_collaborators_list_matrix(self) -> None:
        private_url = self._action_url(self.private_list.id, "collaborators")
        self.assertEqual(self._get(private_url).status_code, 401)
        response = self._get(private_url, self.reader)
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertIsInstance(body, list)
        self.assertEqual([c["role"] for c in body], ["editor", "reader"])
        self.assertEqual(list(body[0].keys()), COLLABORATOR_KEYS)
        self.assertEqual(list(body[0]["user"].keys()), USER_COMPACT_KEYS)

        stranger = self._get(private_url, self.stranger)
        self.assertEqual(stranger.status_code, 403)
        self.assertEqual(
            payload(stranger),
            _err("You do not have access to this reading list.", PERMISSION_DENIED),
        )

        # Public list roster: owner/editor only (reader excluded).
        public_url = self._action_url(self.public_list.id, "collaborators")
        self.assertEqual(self._get(public_url, self.editor).status_code, 200)
        for user in (None, self.reader, self.stranger):
            response = self._get(public_url, user)
            # Anonymous is unauthenticated; authenticated non-editors get 403.
            expected_status = 401 if user is None else 403
            self.assertEqual(response.status_code, expected_status, user)
            if expected_status == 403:
                self.assertEqual(
                    payload(response),
                    _err(
                        "You do not have access to this reading list.",
                        PERMISSION_DENIED,
                    ),
                )

    def test_collaborator_create_frontend_shape_and_upsert(self) -> None:
        url = self._action_url(self.private_list.id, "collaborators")
        target = CustomUser.objects.create_user(
            username="rl-newbie", email="newbie@example.com", password="pw12345!"
        )
        # Frontend sends {username, role} only.
        response = self._post(
            url, {"username": "rl-newbie", "role": "reader"}, self.owner
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(list(body.keys()), COLLABORATOR_KEYS)
        self.assertEqual(body["role"], "reader")
        self.assertEqual(body["user"]["username"], "rl-newbie")
        # Re-adding updates the role and returns 200.
        response = self._post(
            url, {"username": "rl-newbie", "role": "editor"}, self.owner
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["role"], "editor")
        # user_id without role defaults to editor; user_id wins over username.
        response = self._post(
            url, {"user_id": target.id, "username": "ghost"}, self.owner
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["role"], "editor")

    def test_collaborator_create_validation(self) -> None:
        url = self._action_url(self.private_list.id, "collaborators")
        cases = [
            ({}, _err("Provide a user_id or username.")),
            ({"user_id": 0}, _err("Provide a user_id or username.")),
            (
                {"username": ""},
                _err(
                    "This field may not be blank.",
                    errors={"username": ["This field may not be blank."]},
                ),
            ),
            (
                {"user_id": "abc", "role": "reader"},
                _err(
                    "A valid integer is required.",
                    errors={"user_id": ["A valid integer is required."]},
                ),
            ),
            (
                {"user_id": 2147483648, "role": "reader"},
                _err(
                    "Ensure this value is less than or equal to 2147483647.",
                    errors={
                        "user_id": [
                            "Ensure this value is less than or equal to 2147483647."
                        ]
                    },
                ),
            ),
            (
                {"username": "rl-stranger", "role": "bogus"},
                _err(
                    '"bogus" is not a valid choice.',
                    errors={"role": ['"bogus" is not a valid choice.']},
                ),
            ),
            ({"username": "rl-owner"}, _err("The owner already has full access.")),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                response = self._post(url, body, self.owner)
                self.assertEqual(response.status_code, 400, body)
                self.assertEqual(payload(response), expected, body)
        for body in (
            {"username": "ghost"},
            {"user_id": 999999},
            {"user_id": 2147483647},
        ):
            response = self._post(url, body, self.owner)
            self.assertEqual(response.status_code, 404, body)
            self.assertEqual(
                payload(response), _err("User not found.", "not_found"), body
            )
        # username is not trimmed (trim_whitespace=False): lookup fails.
        response = self._post(url, {"username": "  rl-stranger  "}, self.owner)
        self.assertEqual(response.status_code, 404)
        # Only the owner manages collaborators.
        response = self._post(url, {"username": "rl-stranger"}, self.editor)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            payload(response),
            _err("Only the owner can manage collaborators.", PERMISSION_DENIED),
        )
        self.assertEqual(self._post(url, {"username": "rl-stranger"}).status_code, 401)

    def test_collaborator_update_and_delete(self) -> None:
        collaborator = ReadingListCollaborator.objects.get(
            reading_list=self.private_list, user=self.reader
        )
        url = f"/reading-lists/{self.private_list.id}/collaborators/{collaborator.id}/"
        response = self._put(url, {"role": "editor"}, self.owner)
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["role"], "editor")
        self.assertEqual(list(payload(response).keys()), COLLABORATOR_KEYS)

        cases = [
            (
                {},
                _err(
                    "This field is required.",
                    errors={"role": ["This field is required."]},
                ),
            ),
            (
                {"role": "bogus"},
                _err(
                    '"bogus" is not a valid choice.',
                    errors={"role": ['"bogus" is not a valid choice.']},
                ),
            ),
            (
                {"role": None},
                _err(
                    "This field may not be null.",
                    errors={"role": ["This field may not be null."]},
                ),
            ),
        ]
        for body, expected in cases:
            response = self._put(url, body, self.owner)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(payload(response), expected, body)

        response = self._put(url, {"role": "reader"}, self.editor)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            payload(response),
            _err("Only the owner can manage collaborators.", PERMISSION_DENIED),
        )
        missing = f"/reading-lists/{self.private_list.id}/collaborators/{uuid.uuid4()}/"
        missing_response = self._put(missing, {"role": "reader"}, self.owner)
        self.assertEqual(missing_response.status_code, 404)
        self.assertEqual(
            payload(missing_response),
            _err("No ReadingListCollaborator matches the given query.", "not_found"),
        )
        other_list = ReadingListCollaborator.objects.get(
            reading_list=self.public_list, user=self.reader
        )
        wrong_list = (
            f"/reading-lists/{self.private_list.id}/collaborators/{other_list.id}/"
        )
        self.assertEqual(
            self._put(wrong_list, {"role": "reader"}, self.owner).status_code, 404
        )

        self.assertEqual(self._delete(url, self.editor).status_code, 403)
        response = self._delete(url, self.owner)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            ReadingListCollaborator.objects.filter(pk=collaborator.id).exists()
        )
        self.assertEqual(self._delete(url, self.owner).status_code, 404)

    def test_session_auth_also_works(self) -> None:
        self.client.force_login(self.owner)
        response = self.client.get("/users/reading-lists/")
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            "/reading-lists/create/",
            data=json.dumps({"title": "Session Made"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertIsInstance(Novel.objects.count(), int)
