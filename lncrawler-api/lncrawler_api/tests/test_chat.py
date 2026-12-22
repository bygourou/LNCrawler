"""Tests for the chat API."""

import json
import uuid
from typing import Any

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from lncrawler_api.models import ChatMessage


class ChatTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(
            username="chatter", password="pw"
        )
        self.list_url = reverse("api:list_chat")
        self.add_url = reverse("api:add_chat_message")

    def _post(
        self, payload: dict[str, Any], authenticated: bool = False
    ) -> Any:  # test-client response (django-stubs gap, cf. helpers.payload)
        if authenticated:
            self.client.force_login(self.user)
        return self.client.post(
            self.add_url, data=json.dumps(payload), content_type="application/json"
        )

    def test_anonymous_requires_author_name(self) -> None:
        response = self._post({"message": "hello"})
        self.assertEqual(response.status_code, 400)

    def test_anonymous_can_post_with_name(self) -> None:
        response = self._post({"message": "hello", "author_name": "anon"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["author_name"], "anon")
        self.assertIsNone(response.json()["user"])

    def test_anonymous_cannot_impersonate_registered_username(self) -> None:
        for name in ("chatter", "Chatter"):
            response = self._post({"message": "hello", "author_name": name})
            self.assertEqual(response.status_code, 400)

    def test_authenticated_author_name_autofilled(self) -> None:
        response = self._post({"message": "hello"}, authenticated=True)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["author_name"], "chatter")
        self.assertIsNotNone(response.json()["user"])

    def test_authenticated_author_name_cannot_be_spoofed(self) -> None:
        response = self._post(
            {"message": "hello", "author_name": "someoneelse"}, authenticated=True
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["author_name"], "chatter")

    def test_list_is_newest_first_and_paginated(self) -> None:
        for i in range(3):
            ChatMessage.objects.create(author_name="a", message=f"m{i}")
        response = self.client.get(self.list_url, {"page_size": 2})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 3)
        self.assertEqual(body["total_pages"], 2)
        self.assertIsNotNone(body["next"])
        self.assertIsNone(body["previous"])
        self.assertEqual([m["message"] for m in body["results"]], ["m2", "m1"])

    def test_list_past_last_page_is_404(self) -> None:
        ChatMessage.objects.create(author_name="a", message="m")
        response = self.client.get(self.list_url, {"page": 2})
        self.assertEqual(response.status_code, 404)

    def test_reply_carries_parent_preview(self) -> None:
        parent = self._post({"message": "parent", "author_name": "a"}).json()
        response = self._post(
            {"message": "child", "author_name": "b", "parent_id": parent["id"]}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["parent"]["id"], parent["id"])
        self.assertEqual(response.json()["parent"]["message"], "parent")

    def test_reply_to_unknown_parent_is_400(self) -> None:
        import uuid

        response = self._post(
            {"message": "child", "author_name": "b", "parent_id": str(uuid.uuid4())}
        )
        self.assertEqual(response.status_code, 400)

    def test_message_too_long_is_400(self) -> None:
        response = self._post({"message": "x" * 10001, "author_name": "a"})
        self.assertEqual(response.status_code, 400)

    def test_missing_or_blank_message_is_400(self) -> None:
        self.assertEqual(self._post({"author_name": "a"}).status_code, 400)
        self.assertEqual(
            self._post({"message": "   ", "author_name": "a"}).status_code, 400
        )

    def test_invalid_contains_spoiler_is_400(self) -> None:
        response = self._post(
            {"message": "hi", "author_name": "a", "contains_spoiler": "not-a-bool"}
        )
        self.assertEqual(response.status_code, 400)

    def test_invalid_parent_id_format_is_400(self) -> None:
        response = self._post(
            {"message": "hi", "author_name": "a", "parent_id": "not-a-uuid"}
        )
        self.assertEqual(response.status_code, 400)

    def test_list_invalid_query_params_are_400(self) -> None:
        for params in ({"page": "abc"}, {"page_size": "abc"}, {"page_size": 101}):
            response = self.client.get(self.list_url, params)
            self.assertEqual(response.status_code, 400, params)

    def test_contains_spoiler_round_trip(self) -> None:
        response = self._post(
            {"message": "spoiled", "author_name": "a", "contains_spoiler": True}
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["contains_spoiler"])


class ChatEditTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(
            username="chatter", password="pw"
        )
        self.other = get_user_model().objects.create_user(
            username="other", password="pw", email="other@example.com"
        )
        self.message = ChatMessage.objects.create(user=self.user, message="original")
        self.anon_message = ChatMessage.objects.create(
            author_name="anon", message="anon text"
        )

    def _put(
        self, message_id: int | uuid.UUID, payload: dict[str, Any]
    ) -> Any:  # test-client response (django-stubs gap, cf. helpers.payload)
        url = reverse("api:edit_chat_message", args=[message_id])
        return self.client.put(
            url, data=json.dumps(payload), content_type="application/json"
        )

    def test_anonymous_cannot_edit_is_401(self) -> None:
        response = self._put(self.message.id, {"message": "changed"})
        self.assertEqual(response.status_code, 401)
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "original")

    def test_other_user_cannot_edit_is_403(self) -> None:
        self.client.force_login(self.other)
        response = self._put(self.message.id, {"message": "changed"})
        self.assertEqual(response.status_code, 403)
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "original")

    def test_cannot_edit_anonymous_message_is_403(self) -> None:
        self.client.force_login(self.user)
        response = self._put(self.anon_message.id, {"message": "changed"})
        self.assertEqual(response.status_code, 403)
        self.anon_message.refresh_from_db()
        self.assertEqual(self.anon_message.message, "anon text")

    def test_owner_can_edit(self) -> None:
        self.client.force_login(self.user)
        response = self._put(self.message.id, {"message": "  changed  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["message"], "changed")
        self.assertTrue(response.json()["edited"])
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "changed")
        self.assertTrue(self.message.edited)

    def test_blank_message_is_400(self) -> None:
        self.client.force_login(self.user)
        response = self._put(self.message.id, {"message": "   "})
        self.assertEqual(response.status_code, 400)
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "original")
        self.assertFalse(self.message.edited)

    def test_message_too_long_is_400(self) -> None:
        self.client.force_login(self.user)
        response = self._put(self.message.id, {"message": "x" * 10001})
        self.assertEqual(response.status_code, 400)
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "original")

    def test_missing_message_is_400(self) -> None:
        self.client.force_login(self.user)
        response = self._put(self.message.id, {})
        self.assertEqual(response.status_code, 400)
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "original")

    def test_unknown_message_is_404(self) -> None:
        import uuid

        self.client.force_login(self.user)
        response = self._put(uuid.uuid4(), {"message": "changed"})
        self.assertEqual(response.status_code, 404)


# --- Characterization: exact published bodies, pinned before the Ninja port ------
# Every assertion below was green against the published API first; the Ninja port must
# keep status + parsed body identical (accepted differences are updated
# here with a note when they become unavoidable).


def _invalid(field: str, message: str) -> dict[str, Any]:
    return {
        "detail": message,
        "code": "invalid",
        "errors": {field: [message]},
    }


class ChatListCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="chatter", password="pw"
        )
        self.list_url = reverse("api:list_chat")

    def test_empty_envelope_exact(self) -> None:
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "count": 0,
                "next": None,
                "previous": None,
                "total_pages": 1,
                "results": [],
            },
        )

    def test_item_shape_and_absolute_links_keep_other_params(self) -> None:
        ChatMessage.objects.create(author_name="a", message="m1")
        ChatMessage.objects.create(user=self.user, message="m2")
        response = self.client.get(f"{self.list_url}?q=abc&page=1&page_size=1")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        (item,) = body["results"]
        self.assertEqual(
            set(item),
            {
                "id",
                "author_name",
                "message",
                "contains_spoiler",
                "created_at",
                "edited",
                "user",
                "parent",
            },
        )
        uuid.UUID(item["id"])
        self.assertEqual(item["author_name"], "chatter")
        self.assertEqual(
            item["user"],
            {"id": self.user.id, "username": "chatter", "profile_pic": None},
        )
        self.assertIsNone(item["parent"])
        self.assertFalse(item["edited"])
        self.assertFalse(item["contains_spoiler"])
        self.assertTrue(body["next"].startswith("http://testserver/chat/?"))
        self.assertIn("q=abc", body["next"])
        self.assertIn("page=2", body["next"])
        self.assertIn("page_size=1", body["next"])

        page2 = self.client.get(f"{self.list_url}?q=abc&page=2&page_size=1")
        body2 = page2.json()
        self.assertIsNone(body2["next"])
        # Page 1 links drop the page parameter entirely (the published behaviour).
        self.assertNotIn("page=", body2["previous"])
        self.assertIn("q=abc", body2["previous"])
        self.assertEqual(body2["results"][0]["author_name"], "a")
        self.assertIsNone(body2["results"][0]["user"])

    def test_pagination_validation_exact_bodies(self) -> None:
        ChatMessage.objects.create(author_name="a", message="m")
        positive = "Must be a positive integer."
        cases = [
            ("page=abc", _invalid("page", positive)),
            ("page=0", _invalid("page", positive)),
            ("page=-1", _invalid("page", positive)),
            ("page=1.5", _invalid("page", positive)),
            ("page=", _invalid("page", positive)),
            ("page=1_0", _invalid("page", positive)),
            ("page=1,2", _invalid("page", positive)),
            ("page_size=abc", _invalid("page_size", positive)),
            ("page_size=0", _invalid("page_size", positive)),
            ("page_size=-5", _invalid("page_size", positive)),
            ("page_size=1.5", _invalid("page_size", positive)),
            ("page_size=", _invalid("page_size", positive)),
            ("page_size=101", _invalid("page_size", "Must be at most 100.")),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                response = self.client.get(f"{self.list_url}?{query}")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)

    def test_page_size_at_max_and_repeated_page_param(self) -> None:
        ChatMessage.objects.create(author_name="a", message="m")
        ok = self.client.get(f"{self.list_url}?page_size=100")
        self.assertEqual(ok.status_code, 200)
        # Repeated params: the last value wins (QueryDict .get semantics).
        repeated = self.client.get(f"{self.list_url}?page=9&page=1")
        self.assertEqual(repeated.status_code, 200)
        repeated_bad_last = self.client.get(f"{self.list_url}?page=1&page=9")
        self.assertEqual(repeated_bad_last.status_code, 404)
        self.assertEqual(
            repeated_bad_last.json(),
            {"detail": "Invalid page.", "code": "not_found"},
        )

    def test_past_end_exact_404_body(self) -> None:
        ChatMessage.objects.create(author_name="a", message="m")
        response = self.client.get(f"{self.list_url}?page=2")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(), {"detail": "Invalid page.", "code": "not_found"}
        )

    def test_invalid_token_is_401_even_though_public(self) -> None:
        response = self.client.get(self.list_url, HTTP_AUTHORIZATION="Token deadbeef")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json(),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )
        # The published 401 names the Token keyword, as every 401 does.
        self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_valid_token_lists_messages(self) -> None:
        from auth_app.models import ApiToken

        ChatMessage.objects.create(author_name="a", message="m")
        token = ApiToken.objects.create(user=self.user)
        response = self.client.get(
            self.list_url, HTTP_AUTHORIZATION=f"Token {token.key}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)

    def test_profile_pic_is_absolute_url_in_list(self) -> None:
        from django.core.files.base import ContentFile

        self.user.profile_pic.save(
            "chat-avatar-test.png", ContentFile(b"fake-image-bytes"), save=True
        )
        self.addCleanup(self.user.profile_pic.delete, save=False)
        ChatMessage.objects.create(user=self.user, message="with pic")
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        user = response.json()["results"][0]["user"]
        self.assertEqual(
            user["profile_pic"],
            "http://testserver/media/profile_pics/chat-avatar-test.png",
        )
        self.assertEqual(user["username"], "chatter")

    def test_created_at_is_iso_datetime_in_list(self) -> None:
        from datetime import datetime

        ChatMessage.objects.create(author_name="a", message="m")
        response = self.client.get(self.list_url)
        created_at = response.json()["results"][0]["created_at"]
        self.assertRegex(
            created_at,
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:\d{2}|Z)$",
        )
        self.assertIsNotNone(datetime.fromisoformat(created_at).tzinfo)


class ChatAddCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="chatter", password="pw"
        )
        self.add_url = reverse("api:add_chat_message")

    def _post_raw(self, data: Any, **extra: Any) -> Any:
        return self.client.post(
            self.add_url, data=data, content_type="application/json", **extra
        )

    def _post(self, payload: Any, **extra: Any) -> Any:
        return self._post_raw(json.dumps(payload), **extra)

    def test_success_anonymous_exact_shape(self) -> None:
        response = self._post({"message": " hi ", "author_name": " anon "})
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["message"], "hi")
        self.assertEqual(body["author_name"], "anon")
        self.assertIsNone(body["user"])
        self.assertIsNone(body["parent"])
        self.assertFalse(body["contains_spoiler"])
        self.assertFalse(body["edited"])

    def test_success_authenticated_exact_user_and_spoofing(self) -> None:
        self.client.force_login(self.user)
        response = self._post({"message": "hello", "author_name": "someoneelse"})
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["author_name"], "chatter")
        self.assertEqual(
            body["user"],
            {"id": self.user.id, "username": "chatter", "profile_pic": None},
        )

    def test_author_resolution_exact_bodies(self) -> None:
        required = _invalid(
            "author_name", "Author name is required for anonymous messages"
        )
        for payload in (
            {"message": "hi"},
            {"message": "hi", "author_name": None},
            {"message": "hi", "author_name": ""},
            {"message": "hi", "author_name": "   "},
        ):
            with self.subTest(payload=payload):
                response = self._post(payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), required)

        impersonation = _invalid(
            "author_name",
            "This name belongs to a registered user. "
            "Please log in or pick another name.",
        )
        for name in ("chatter", "CHATTER", " chatter "):
            with self.subTest(name=name):
                response = self._post({"message": "hi", "author_name": name})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), impersonation)

        too_long = _invalid("author_name", "Author name must be at most 100 characters")
        response = self._post({"message": "hi", "author_name": "x" * 101})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), too_long)
        # Authenticated requests hit the same length rule before attribution.
        self.client.force_login(self.user)
        response = self._post({"message": "hi", "author_name": "x" * 101})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), too_long)

    def test_author_name_authenticated_blank_variants_autofill(self) -> None:
        self.client.force_login(self.user)
        for payload in (
            {"message": "hi"},
            {"message": "hi", "author_name": None},
            {"message": "hi", "author_name": "   "},
        ):
            with self.subTest(payload=payload):
                response = self._post(payload)
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["author_name"], "chatter")

    def test_message_field_exact_bodies(self) -> None:
        cases = [
            (
                {"author_name": "a"},
                _invalid("message", "This field is required."),
            ),
            (
                {"author_name": "a", "message": "   "},
                _invalid("message", "This field may not be blank."),
            ),
            (
                {"author_name": "a", "message": None},
                _invalid("message", "This field may not be null."),
            ),
            (
                {"author_name": "a", "message": True},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"author_name": "a", "message": ["x"]},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"author_name": "a", "message": {"x": 1}},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"author_name": "a", "message": "x" * 10001},
                _invalid(
                    "message",
                    "Ensure this field has no more than 10000 characters.",
                ),
            ),
            (
                {"author_name": "a", "message": "hi", "contains_spoiler": None},
                _invalid("contains_spoiler", "This field may not be null."),
            ),
        ]
        for payload, expected in cases:
            with self.subTest(payload=str(payload)[:60]):
                response = self._post(payload)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)

    def test_numeric_message_and_author_name_are_coerced(self) -> None:
        response = self._post({"message": 123, "author_name": 456})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["message"], "123")
        self.assertEqual(response.json()["author_name"], "456")

    def test_contains_spoiler_coercions_and_invalid(self) -> None:
        valid_cases: list[tuple[Any, bool]] = [
            (True, True),
            (False, False),
            (1, True),
            (0, False),
            ("true", True),
            ("false", False),
            ("True", True),
            ("1", True),
            ("0", False),
            ("yes", True),
            ("no", False),
        ]
        for value, expected in valid_cases:
            with self.subTest(value=value):
                response = self._post(
                    {"message": "hi", "author_name": "a", "contains_spoiler": value}
                )
                self.assertEqual(response.status_code, 201, response.content)
                self.assertIs(response.json()["contains_spoiler"], expected)
        invalid = _invalid("contains_spoiler", "Must be a valid boolean.")
        invalid_values: list[Any] = ["not-a-bool", 2, [], {}]
        for value in invalid_values:
            with self.subTest(value=value):
                response = self._post(
                    {"message": "hi", "author_name": "a", "contains_spoiler": value}
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), invalid)

    def test_parent_id_variants(self) -> None:
        parent = ChatMessage.objects.create(author_name="a", message="p" * 250)
        ok = self._post(
            {"message": "child", "author_name": "b", "parent_id": str(parent.id)}
        )
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(
            ok.json()["parent"],
            {"id": str(parent.id), "author_name": "a", "message": "p" * 200},
        )
        for payload in (
            {"message": "hi", "author_name": "b", "parent_id": None},
            {"message": "hi", "author_name": "b"},
        ):
            response = self._post(payload)
            self.assertEqual(response.status_code, 201)
            self.assertIsNone(response.json()["parent"])

        # The published API accepts ints (bool included) as UUID(int=...):
        # those parse, then miss the parent lookup like any unknown id.
        by_int = self._post(
            {"message": "child", "author_name": "b", "parent_id": parent.id.int}
        )
        self.assertEqual(by_int.status_code, 201)
        self.assertEqual(by_int.json()["parent"]["id"], str(parent.id))
        for parent_id in (123, True):
            with self.subTest(parent_id=parent_id):
                response = self._post(
                    {"message": "hi", "author_name": "b", "parent_id": parent_id}
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"detail": "Parent message not found", "code": "invalid"},
                )

        invalid = _invalid("parent_id", "Must be a valid UUID.")
        invalid_parent_ids: list[Any] = ["not-a-uuid", ["x"], 1.5]
        for parent_id in invalid_parent_ids:
            with self.subTest(parent_id=parent_id):
                response = self._post(
                    {"message": "hi", "author_name": "b", "parent_id": parent_id}
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), invalid)

        unknown = self._post(
            {
                "message": "hi",
                "author_name": "b",
                "parent_id": str(uuid.uuid4()),
            }
        )
        self.assertEqual(unknown.status_code, 400)
        self.assertEqual(
            unknown.json(),
            {"detail": "Parent message not found", "code": "invalid"},
        )

    def test_author_resolution_runs_before_parent_lookup(self) -> None:
        response = self._post({"message": "hi", "parent_id": str(uuid.uuid4())})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _invalid("author_name", "Author name is required for anonymous messages"),
        )

    def test_unknown_fields_are_ignored(self) -> None:
        response = self._post(
            {"message": "hi", "author_name": "a", "surprise": 1, "user": 999}
        )
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json()["user"])

    def test_malformed_nonobject_and_empty_bodies(self) -> None:
        malformed = self._post_raw("{not json")
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(malformed.json()["code"], "parse_error")
        self.assertTrue(malformed.json()["detail"].startswith("JSON parse error -"))

        # Characterization (accepted, pinned; same as library folders):
        # The published API detailed "Invalid data. Expected a dictionary, but got
        # list."; Ninja reports the missing inner field instead and
        # cannot reconstruct the received type from its errors.
        nonobject = self._post([1, 2])
        self.assertEqual(nonobject.status_code, 400)
        self.assertEqual(
            nonobject.json(), _invalid("message", "This field is required.")
        )

        empty = self._post_raw(b"")
        self.assertEqual(empty.status_code, 400, empty.content)
        self.assertEqual(empty.json(), _invalid("message", "This field is required."))

    def test_text_plain_json_is_accepted_characterization(self) -> None:
        # Characterization (accepted, pinned; same as library folders):
        # Ninja parses the body as JSON regardless of content type;
        # The published API rejected text/plain with 415.
        response = self.client.post(
            self.add_url,
            data=json.dumps({"message": "hi", "author_name": "a"}),
            content_type="text/plain",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["message"], "hi")

    def test_token_auth_and_invalid_token(self) -> None:
        from auth_app.models import ApiToken

        token = ApiToken.objects.create(user=self.user)
        by_token = self._post(
            {"message": "hi"}, HTTP_AUTHORIZATION=f"Token {token.key}"
        )
        self.assertEqual(by_token.status_code, 201)
        self.assertEqual(by_token.json()["author_name"], "chatter")

        bad = self._post(
            {"message": "hi", "author_name": "a"},
            HTTP_AUTHORIZATION="Token deadbeef",
        )
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(
            bad.json(),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )

    def test_session_csrf_enforced_only_for_session_users(self) -> None:
        from django.test import Client

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        response = csrf_client.post(
            self.add_url,
            data=json.dumps({"message": "hi"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "permission_denied")
        self.assertTrue(response.json()["detail"].startswith("CSRF Failed:"))

        anon_csrf = Client(enforce_csrf_checks=True)
        ok = anon_csrf.post(
            self.add_url,
            data=json.dumps({"message": "hi", "author_name": "a"}),
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 201)


class ChatEditCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="chatter", password="pw"
        )
        self.other = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="other", password="pw", email="other@example.com"
        )
        self.message = ChatMessage.objects.create(
            user=self.user, message="original", contains_spoiler=True
        )
        self.anon_message = ChatMessage.objects.create(
            author_name="anon", message="anon text"
        )

    def _put(self, message_id: Any, payload: Any, **extra: Any) -> Any:
        url = reverse("api:edit_chat_message", args=[message_id])
        return self.client.put(
            url, data=json.dumps(payload), content_type="application/json", **extra
        )

    def test_owner_success_exact_and_other_fields_untouched(self) -> None:
        parent = ChatMessage.objects.create(author_name="a", message="parent")
        reply = ChatMessage.objects.create(
            user=self.user, message="reply", parent=parent
        )
        self.client.force_login(self.user)
        response = self._put(
            reply.id, {"message": " changed ", "contains_spoiler": False}
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["message"], "changed")
        self.assertTrue(body["edited"])
        self.assertEqual(body["parent"]["id"], str(parent.id))
        # contains_spoiler is not an edit input: the unknown field is ignored.
        self.assertFalse(ChatMessage.objects.get(id=reply.id).contains_spoiler)

        untouched = self._put(self.message.id, {"message": "new"})
        self.assertEqual(untouched.status_code, 200)
        self.assertTrue(untouched.json()["contains_spoiler"])

    def test_exact_error_bodies_auth_and_ownership(self) -> None:
        anonymous = self._put(self.message.id, {"message": "changed"})
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(
            anonymous.json(),
            {
                "detail": "Authentication credentials were not provided.",
                "code": "not_authenticated",
            },
        )
        self.assertEqual(anonymous.headers["WWW-Authenticate"], "Token")

        bad_token = self._put(
            self.message.id,
            {"message": "changed"},
            HTTP_AUTHORIZATION="Token deadbeef",
        )
        self.assertEqual(bad_token.status_code, 401)
        self.assertEqual(bad_token.json()["code"], "authentication_failed")

        forbidden_body = {
            "detail": "You can only edit your own messages",
            "code": "permission_denied",
        }
        self.client.force_login(self.other)
        response = self._put(self.message.id, {"message": "changed"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), forbidden_body)

        self.client.force_login(self.user)
        response = self._put(self.anon_message.id, {"message": "changed"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), forbidden_body)

    def test_field_validation_exact_bodies(self) -> None:
        self.client.force_login(self.user)
        cases = [
            ({}, _invalid("message", "This field is required.")),
            (
                {"message": "   "},
                _invalid("message", "This field may not be blank."),
            ),
            (
                {"message": None},
                _invalid("message", "This field may not be null."),
            ),
            (
                {"message": True},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"message": "x" * 10001},
                _invalid(
                    "message",
                    "Ensure this field has no more than 10000 characters.",
                ),
            ),
        ]
        for payload, expected in cases:
            with self.subTest(payload=str(payload)[:40]):
                response = self._put(self.message.id, payload)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)
                self.message.refresh_from_db()
                self.assertEqual(self.message.message, "original")

        numeric = self._put(self.message.id, {"message": 123})
        self.assertEqual(numeric.status_code, 200)
        self.assertEqual(numeric.json()["message"], "123")

    def test_unknown_and_malformed_ids_are_json_404(self) -> None:
        self.client.force_login(self.user)
        unknown = self._put(uuid.uuid4(), {"message": "changed"})
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(
            unknown.json(),
            {
                "detail": "No ChatMessage matches the given query.",
                "code": "not_found",
            },
        )
        malformed = self.client.put(
            "/chat/not-a-uuid/edit/",
            data=json.dumps({"message": "changed"}),
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(
            malformed.json(), {"detail": "Not found.", "code": "not_found"}
        )

    def test_validation_precedes_ownership_and_existence_characterization(self) -> None:
        # Characterization (accepted, pinned; same as library folders):
        # The published API checked existence/ownership before validating the input
        # (403/404 below); Ninja validates the payload before the view
        # runs, so an invalid body is a 400 that leaks nothing.
        expected = _invalid("message", "This field is required.")
        self.client.force_login(self.other)
        response = self._put(self.message.id, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), expected)

        self.client.force_login(self.user)
        ghost = self._put(uuid.uuid4(), {})
        self.assertEqual(ghost.status_code, 400)
        self.assertEqual(ghost.json(), expected)

    def test_valid_token_can_edit_own_message(self) -> None:
        from auth_app.models import ApiToken

        token = ApiToken.objects.create(user=self.user)
        response = self._put(
            self.message.id,
            {"message": "changed by token"},
            HTTP_AUTHORIZATION=f"Token {token.key}",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["message"], "changed by token")
        self.assertTrue(response.json()["edited"])
        self.message.refresh_from_db()
        self.assertEqual(self.message.message, "changed by token")
