"""Characterization tests for the auth domain (login, register, profile, ...).

Pinned to the published API first, then kept green through the
Django Ninja port: every assertion pins the exact status and body the
frontend sees today (throttling, password validators, multipart profile
images included). URL names resolve through the ``api:`` namespace once
the Ninja router is registered and through the legacy names before that.
"""

import base64
import json
import re
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, cast

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings
from django.test.client import encode_multipart
from django.urls import reverse
from django.utils import timezone

from api_project.ninja_api import _parse_html_body
from auth_app.models import ApiToken, CustomUser, PasswordResetToken
from lncrawler_api.models import (
    Chapter,
    NovelBookmark,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.models.users_models import ProfilePinnedNovel
from lncrawler_api.services.rate_limit import ScopedAnonRateThrottle
from lncrawler_api.tests.helpers import make_novel, payload

STRONG = "Str0ng!Passw0rd"
STRONG2 = "OtherStr0ng!Pass9"
OLD = "OldStr0ng!Pass1"

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def url(name: str) -> str:
    return reverse(f"api:{name}")


def body(response: Any) -> Any:
    return payload(response)


class AuthClientMixin:
    client: Client

    def post_json(self, name: str, data: Any, **extra: Any) -> Any:
        return self.client.post(
            url(name), data=json.dumps(data), content_type="application/json", **extra
        )

    def patch_json(self, name: str, data: Any, **extra: Any) -> Any:
        return self.client.patch(
            url(name), data=json.dumps(data), content_type="application/json", **extra
        )

    def put_json(self, name: str, data: Any, **extra: Any) -> Any:
        return self.client.put(
            url(name), data=json.dumps(data), content_type="application/json", **extra
        )

    def multipart(
        self, method: str, name: str, data: dict[str, Any], **extra: Any
    ) -> Any:
        boundary = "----authTestBoundary1234"
        return self.client.generic(
            method,
            url(name),
            data=encode_multipart(boundary, data),
            content_type=f"multipart/form-data; boundary={boundary}",
            **extra,
        )


def make_user(username: str = "contractuser", **kwargs: Any) -> CustomUser:
    kwargs.setdefault("email", f"{username}@example.com")
    kwargs.setdefault("password", OLD)
    return CustomUser.objects.create_user(username=username, **kwargs)


def token_key(user: CustomUser) -> str:
    token, _ = ApiToken.objects.get_or_create(user=user)
    return token.key


def token_header(user: CustomUser) -> dict[str, str]:
    return {"HTTP_AUTHORIZATION": f"Token {token_key(user)}"}


def me_defaults(
    username: str = "contractuser", email: str = "contractuser@example.com"
) -> dict[str, Any]:
    return {
        "username": username,
        "email": email,
        "profile_pic": None,
        "banner": None,
        "bio": "",
        "social_links": {},
        "privacy_settings": {},
        "chapters_read_count": 0,
        "chapters_not_read_yet_count": 0,
        "preferred_ui_language": "",
        "preferred_languages": [],
        "language_filter_enabled": True,
        "discoverable": True,
        "show_r18": "blur",
        "pinned_novels": [],
    }


class RegisterTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def test_success_returns_token_and_me_user(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "brandnew",
                "email": "brandnew@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 201, body(response))
        data = body(response)
        self.assertEqual(set(data), {"token", "user"})
        self.assertTrue(
            ApiToken.objects.filter(
                key=data["token"], user__username="brandnew"
            ).exists()
        )
        user = data["user"]
        self.assertEqual(user["username"], "brandnew")
        self.assertEqual(user["email"], "brandnew@example.com")
        self.assertIsNone(user["last_login"])
        for key, value in me_defaults("brandnew", "brandnew@example.com").items():
            self.assertEqual(user[key], value, key)
        self.assertIn("id", user)
        self.assertIn("date_joined", user)

    def test_empty_body(self) -> None:
        response = self.post_json("register", {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "This field is required.",
                "code": "invalid",
                "errors": {
                    "username": ["This field is required."],
                    "password": ["This field is required."],
                    "password2": ["This field is required."],
                    "email": ["This field is required."],
                },
            },
        )

    def test_no_body_at_all(self) -> None:
        response = self.client.post(
            url("register"), data="", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["username"], ["This field is required."]
        )

    def test_blank_fields(self) -> None:
        response = self.post_json(
            "register",
            {"username": "  ", "email": "", "password": "", "password2": "x"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "This field may not be blank.",
                "code": "invalid",
                "errors": {
                    "username": ["This field may not be blank."],
                    "password": ["This field may not be blank."],
                    "email": ["This field may not be blank."],
                },
            },
        )

    def test_weak_password_non_field_error(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "weakuser",
                "email": "weak@example.com",
                "password": "short",
                "password2": "different",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "This password is too short. It must contain at least 8 characters.",
                "code": "invalid",
            },
        )

    def test_password_mismatch(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "mismatchuser",
                "email": "mismatch@example.com",
                "password": STRONG,
                "password2": STRONG + "X",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Password fields didn't match.",
                "code": "invalid",
                "errors": {"password": ["Password fields didn't match."]},
            },
        )

    def test_password_too_similar_to_username(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "similaruser",
                "email": "similar@example.com",
                "password": "similaruser123",
                "password2": "similaruser123",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "The password is too similar to the username.",
                "code": "invalid",
            },
        )

    def test_duplicate_username(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "contractuser",
                "email": "other@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "A user with that username already exists.",
                "code": "invalid",
                "errors": {"username": ["A user with that username already exists."]},
            },
        )

    def test_duplicate_email(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "someoneelse",
                "email": "contractuser@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "user with this email already exists.",
                "code": "invalid",
                "errors": {"email": ["user with this email already exists."]},
            },
        )

    def test_email_case_variant_is_a_new_account_domain_normalized(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "casevariant",
                "email": "ContractUser@Example.COM",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 201, body(response))
        self.assertEqual(body(response)["user"]["email"], "ContractUser@example.com")

    def test_bad_username_characters(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "bad name!",
                "email": "badchars@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 400)
        msg = (
            "Enter a valid username. This value may contain only letters, "
            "numbers, and @/./+/-/_ characters."
        )
        self.assertEqual(
            body(response),
            {"detail": msg, "code": "invalid", "errors": {"username": [msg]}},
        )

    def test_long_and_bad_username_reports_both_messages(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "a" * 150 + "!",
                "email": "long1@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 400)
        regex_msg = (
            "Enter a valid username. This value may contain only letters, "
            "numbers, and @/./+/-/_ characters."
        )
        self.assertEqual(
            body(response)["errors"]["username"],
            [regex_msg, "Ensure this field has no more than 150 characters."],
        )

    def test_long_valid_email(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "longemail",
                "email": "a" * 250 + "@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["email"],
            ["Ensure this field has no more than 254 characters."],
        )

    def test_long_and_invalid_email_reports_max_then_format(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "longbademail",
                "email": "a" * 255,
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["email"],
            [
                "Ensure this field has no more than 254 characters.",
                "Enter a valid email address.",
            ],
        )

    def test_numeric_username_coerced(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": 12345,
                "email": "numeric@example.com",
                "password": STRONG,
                "password2": STRONG,
            },
        )
        self.assertEqual(response.status_code, 201, body(response))
        self.assertEqual(body(response)["user"]["username"], "12345")

    def test_unknown_fields_ignored(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "extrauser",
                "email": "extra@example.com",
                "password": STRONG,
                "password2": STRONG,
                "is_staff": True,
            },
        )
        self.assertEqual(response.status_code, 201, body(response))
        created = CustomUser.objects.get(username="extrauser")
        self.assertFalse(created.is_staff)

    def test_profile_pic_string_in_json_rejected_null_ok(self) -> None:
        response = self.post_json(
            "register",
            {
                "username": "picstring",
                "email": "picstring@example.com",
                "password": STRONG,
                "password2": STRONG,
                "profile_pic": "http://x/y.png",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["profile_pic"],
            ["The submitted data was not a file. Check the encoding type on the form."],
        )
        cache.clear()
        response = self.post_json(
            "register",
            {
                "username": "picnull",
                "email": "picnull@example.com",
                "password": STRONG,
                "password2": STRONG,
                "profile_pic": None,
            },
        )
        self.assertEqual(response.status_code, 201, body(response))

    def test_multipart_register_with_picture(self) -> None:
        response = self.multipart(
            "POST",
            "register",
            {
                "username": "mpuser",
                "email": "mp@example.com",
                "password": STRONG,
                "password2": STRONG,
                "profile_pic": SimpleUploadedFile(
                    "regpic.png", PNG, content_type="image/png"
                ),
            },
        )
        self.assertEqual(response.status_code, 201, body(response))
        pic = body(response)["user"]["profile_pic"]
        self.assertTrue(
            pic.startswith("http://testserver/media/profile_pics/regpic"), pic
        )

    def test_multipart_register_non_image(self) -> None:
        response = self.multipart(
            "POST",
            "register",
            {
                "username": "mpuser2",
                "email": "mp2@example.com",
                "password": STRONG,
                "password2": STRONG,
                "profile_pic": SimpleUploadedFile(
                    "x.txt", b"not an image", content_type="text/plain"
                ),
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["profile_pic"],
            [
                "Upload a valid image. The file you uploaded was either not an image or a corrupted image."
            ],
        )

    def test_malformed_json(self) -> None:
        response = self.client.post(
            url("register"), data="{not json", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        data = body(response)
        self.assertEqual(data["code"], "parse_error")
        self.assertTrue(data["detail"].startswith("JSON parse error - "))


class LoginTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def test_success(self) -> None:
        response = self.post_json(
            "login", {"username": "contractuser", "password": OLD}
        )
        self.assertEqual(response.status_code, 200, body(response))
        data = body(response)
        self.assertEqual(set(data), {"token", "user"})
        self.assertEqual(data["user"]["username"], "contractuser")
        self.assertIsNone(data["user"]["last_login"])
        # The token works, and no session was established by logging in.
        profile = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {token_key(self.user)}"
        )
        self.assertEqual(profile.status_code, 200)
        self.assertNotIn("sessionid", self.client.cookies)

    def test_login_media_urls_use_site_api_url_without_request_context(self) -> None:
        # The published login view built the user payload with no request
        # context, so media URLs fell back to SITE_API_URL instead of
        # the request host (the profile endpoint uses the request).
        from django.conf import settings

        self.user.profile_pic = "profile_pics/preset.png"
        self.user.save()
        response = self.post_json(
            "login", {"username": "contractuser", "password": OLD}
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(
            body(response)["user"]["profile_pic"],
            f"{settings.SITE_API_URL}/media/profile_pics/preset.png",
        )
        profile = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {token_key(self.user)}"
        )
        self.assertEqual(
            body(profile)["profile_pic"],
            "http://testserver/media/profile_pics/preset.png",
        )

    def test_wrong_password(self) -> None:
        response = self.post_json(
            "login", {"username": "contractuser", "password": "wrong"}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            body(response),
            {"detail": "Invalid Credentials", "code": "authentication_failed"},
        )
        self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_unknown_user_same_body(self) -> None:
        response = self.post_json("login", {"username": "nobody", "password": "x"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(body(response)["detail"], "Invalid Credentials")

    def test_inactive_user_rejected(self) -> None:
        self.user.is_active = False
        self.user.save()
        response = self.post_json(
            "login", {"username": "contractuser", "password": OLD}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(body(response)["detail"], "Invalid Credentials")

    def test_empty_and_blank(self) -> None:
        response = self.post_json("login", {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "username": ["This field is required."],
                "password": ["This field is required."],
            },
        )
        cache.clear()
        response = self.post_json("login", {"username": "", "password": ""})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "username": ["This field may not be blank."],
                "password": ["This field may not be blank."],
            },
        )

    def test_null_fields(self) -> None:
        response = self.post_json("login", {"username": None, "password": None})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "username": ["This field may not be null."],
                "password": ["This field may not be null."],
            },
        )

    def test_whitespace_trimmed(self) -> None:
        response = self.post_json(
            "login",
            {"username": " contractuser ", "password": f"  {OLD}  "},
        )
        self.assertEqual(response.status_code, 200, body(response))

    def test_bad_token_header_is_401_even_though_public(self) -> None:
        response = self.post_json(
            "login",
            {"username": "contractuser", "password": OLD},
            HTTP_AUTHORIZATION="Token deadbeef",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(body(response)["detail"], "Invalid token.")

    def test_session_user_without_csrf_is_403(self) -> None:
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(
            url("login"),
            data=json.dumps({"username": "contractuser", "password": OLD}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403, body(response))
        self.assertEqual(body(response)["code"], "permission_denied")
        self.assertTrue(body(response)["detail"].startswith("CSRF Failed:"))


class LogoutTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def test_token_logout_revokes(self) -> None:
        key = token_key(self.user)
        response = self.client.post(url("logout"), HTTP_AUTHORIZATION=f"Token {key}")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(ApiToken.objects.filter(user=self.user).exists())
        profile = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {key}"
        )
        self.assertEqual(profile.status_code, 401)
        self.assertEqual(body(profile)["detail"], "Invalid token.")

    def test_anonymous_is_401(self) -> None:
        response = self.client.post(url("logout"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            body(response),
            {
                "detail": "Authentication credentials were not provided.",
                "code": "not_authenticated",
            },
        )
        self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_session_logout_revokes_token(self) -> None:
        token_header(self.user)
        self.client.force_login(self.user)
        response = self.client.post(url("logout"))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(ApiToken.objects.filter(user=self.user).exists())

    def test_malformed_body_ignored(self) -> None:
        response = self.client.post(
            url("logout"),
            data="{not json",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Token {token_key(self.user)}",
        )
        self.assertEqual(response.status_code, 204)


class ProfileGetTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def test_anonymous_401(self) -> None:
        response = self.client.get(url("user_profile"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            body(response),
            {
                "detail": "Authentication credentials were not provided.",
                "code": "not_authenticated",
            },
        )
        self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_bad_token_401(self) -> None:
        response = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION="Token deadbeef"
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            body(response),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )

    def test_token_get_shape(self) -> None:
        response = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {token_key(self.user)}"
        )
        self.assertEqual(response.status_code, 200, body(response))
        data = body(response)
        self.assertEqual(
            set(data),
            {
                "id",
                "username",
                "email",
                "profile_pic",
                "banner",
                "bio",
                "social_links",
                "privacy_settings",
                "date_joined",
                "last_login",
                "chapters_read_count",
                "chapters_not_read_yet_count",
                "preferred_ui_language",
                "preferred_languages",
                "language_filter_enabled",
                "discoverable",
                "show_r18",
                "pinned_novels",
            },
        )
        for key, value in me_defaults().items():
            self.assertEqual(data[key], value, key)
        self.assertIsNone(data["last_login"])

    def test_session_get(self) -> None:
        self.client.force_login(self.user)
        response = self.client.get(url("user_profile"))
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["username"], "contractuser")
        # force_login stamps last_login.
        self.assertIsNotNone(body(response)["last_login"])

    def test_counts_and_pinned_novels(self) -> None:
        novel = make_novel(title="Counted", slug="counted", novel_path="counted")
        source = NovelFromSource.objects.get(novel=novel)
        source.available_chapters_count = 3
        source.save(update_fields=["available_chapters_count"])
        chapters = [
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=i,
                url=f"http://counted/{i}",
                title=f"Ch {i}",
                has_content=True,
            )
            for i in (1, 2, 3)
        ]
        NovelBookmark.objects.create(user=self.user, novel=novel)
        ReadingHistory.objects.create(
            user=self.user, novel=novel, source=source, current_chapter=chapters[1]
        )
        other = make_novel(title="Pinned", slug="pinned-one", novel_path="pinned-one")
        ProfilePinnedNovel.objects.create(user=self.user, novel=other)
        response = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {token_key(self.user)}"
        )
        self.assertEqual(response.status_code, 200, body(response))
        data = body(response)
        self.assertEqual(data["chapters_read_count"], 2)
        self.assertEqual(data["chapters_not_read_yet_count"], 1)
        self.assertEqual([n["slug"] for n in data["pinned_novels"]], ["pinned-one"])

    def test_login_pinned_novels_serialized_as_anonymous(self) -> None:
        # Login renders the user with no request context: pinned novels see an
        # anonymous viewer (``is_bookmarked`` stays null), unlike the
        # profile endpoint where the viewer is the owner.
        novel = make_novel(title="PinMode", slug="pin-mode", novel_path="pin-mode")
        NovelBookmark.objects.create(user=self.user, novel=novel)
        ProfilePinnedNovel.objects.create(user=self.user, novel=novel)
        profile = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {token_key(self.user)}"
        )
        self.assertIs(body(profile)["pinned_novels"][0]["is_bookmarked"], True)
        cache.clear()
        response = self.post_json(
            "login", {"username": "contractuser", "password": OLD}
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertIsNone(body(response)["user"]["pinned_novels"][0]["is_bookmarked"])


class ProfileUpdateJsonTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()
        self.other = make_user("otheruser")
        self.hdr = token_header(self.user)

    def preset(self) -> None:
        self.user.bio = "preset bio"
        self.user.social_links = {"mal": "preset"}
        self.user.privacy_settings = {"library": "public"}
        self.user.preferred_languages = ["fr"]
        self.user.preferred_ui_language = "fr"
        self.user.language_filter_enabled = False
        self.user.discoverable = False
        self.user.show_r18 = "yes"
        self.user.profile_pic = "profile_pics/preset.png"
        self.user.save()

    def test_patch_partial(self) -> None:
        response = self.patch_json(
            "user_profile", {"bio": "hello", "show_r18": "no"}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        data = body(response)
        self.assertEqual(data["bio"], "hello")
        self.assertEqual(data["show_r18"], "no")
        self.assertEqual(data["username"], "contractuser")

    def test_put_minimal_retains_preset_fields(self) -> None:
        self.preset()
        response = self.put_json(
            "user_profile",
            {"username": "contractuser", "email": "contractuser@example.com"},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        data = body(response)
        self.assertEqual(data["bio"], "preset bio")
        self.assertEqual(data["social_links"], {"mal": "preset"})
        self.assertEqual(data["privacy_settings"], {"library": "public"})
        self.assertEqual(data["preferred_languages"], ["fr"])
        self.assertEqual(data["preferred_ui_language"], "fr")
        self.assertFalse(data["language_filter_enabled"])
        self.assertFalse(data["discoverable"])
        self.assertEqual(data["show_r18"], "yes")
        self.assertTrue(data["profile_pic"].endswith("/media/profile_pics/preset.png"))

    def test_put_empty_requires_username_and_email(self) -> None:
        response = self.put_json("user_profile", {}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "username": ["This field is required."],
                "email": ["This field is required."],
            },
        )

    def test_patch_duplicates(self) -> None:
        response = self.patch_json(
            "user_profile", {"username": "otheruser"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["username"],
            ["A user with that username already exists."],
        )
        response = self.patch_json(
            "user_profile", {"email": "otheruser@example.com"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["email"],
            ["user with this email already exists."],
        )
        response = self.patch_json(
            "user_profile",
            {"username": "contractuser", "email": "contractuser@example.com"},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))

    def test_patch_email_case_variant_of_other_succeeds(self) -> None:
        response = self.patch_json(
            "user_profile", {"email": "OtherUser@Example.com"}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["email"], "OtherUser@Example.com")

    def test_username_validation(self) -> None:
        response = self.patch_json(
            "user_profile", {"username": "bad name!"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["username"],
            [
                (
                    "Enter a valid username. This value may contain only letters, "
                    "numbers, and @/./+/-/_ characters."
                )
            ],
        )
        response = self.patch_json("user_profile", {"username": 999}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["username"], "999")
        response = self.patch_json("user_profile", {"username": "  "}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["username"], ["This field may not be blank."]
        )

    def test_show_r18_validation(self) -> None:
        response = self.patch_json("user_profile", {"show_r18": "maybe"}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["show_r18"], ['"maybe" is not a valid choice.']
        )
        response = self.patch_json("user_profile", {"show_r18": 5}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["show_r18"], ['"5" is not a valid choice.']
        )
        response = self.patch_json("user_profile", {"show_r18": ""}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["show_r18"], ['"" is not a valid choice.']
        )

    def test_social_links(self) -> None:
        response = self.patch_json(
            "user_profile", {"social_links": {"myspace": "x"}}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Unknown social link 'myspace'.",
                "code": "invalid",
                "errors": {"social_links": ["Unknown social link 'myspace'."]},
            },
        )
        response = self.patch_json(
            "user_profile", {"social_links": {"mal": "x" * 101}}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "social_links.mal": [
                    "Ensure this field has no more than 100 characters."
                ]
            },
        )
        response = self.patch_json(
            "user_profile", {"social_links": "hello"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "social_links.non_field_errors": [
                    "Invalid data. Expected a dictionary, but got str."
                ]
            },
        )
        response = self.patch_json(
            "user_profile",
            {"social_links": {"mal": 5, "x": None, "website": ""}},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["social_links"], {"mal": "5"})
        response = self.patch_json("user_profile", {"social_links": None}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["social_links"], {})

    def test_social_links_empty_string(self) -> None:
        response = self.patch_json("user_profile", {"social_links": ""}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "social_links.non_field_errors": [
                    "Invalid data. Expected a dictionary, but got str."
                ]
            },
        )

    def test_privacy_settings(self) -> None:
        response = self.patch_json(
            "user_profile", {"privacy_settings": {"bogus": "public"}}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"privacy_settings": ["Unknown privacy section 'bogus'."]},
        )
        response = self.patch_json(
            "user_profile", {"privacy_settings": {"library": "everyone"}}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"privacy_settings.library": ['"everyone" is not a valid choice.']},
        )
        response = self.patch_json(
            "user_profile", {"privacy_settings": "x"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "privacy_settings.non_field_errors": [
                    "Invalid data. Expected a dictionary, but got str."
                ]
            },
        )
        response = self.patch_json(
            "user_profile", {"privacy_settings": {"library": "public"}}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["privacy_settings"], {"library": "public"})
        response = self.patch_json(
            "user_profile", {"privacy_settings": None}, **self.hdr
        )
        self.assertEqual(body(response)["privacy_settings"], {})

    def test_privacy_section_null_value(self) -> None:
        response = self.patch_json(
            "user_profile", {"privacy_settings": {"library": None}}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"privacy_settings.library": ["This field may not be null."]},
        )

    def test_preferred_languages(self) -> None:
        response = self.patch_json(
            "user_profile", {"preferred_languages": "fr,en"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages": ['Expected a list of items but got type "str".']},
        )
        response = self.patch_json(
            "user_profile", {"preferred_languages": 123}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages": ['Expected a list of items but got type "int".']},
        )
        response = self.patch_json(
            "user_profile", {"preferred_languages": ["xx"]}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages": ["Provide at least one supported language code."]},
        )
        response = self.patch_json(
            "user_profile",
            {"preferred_languages": ["fr", "xx", "en", "fr"]},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_languages"], ["fr", "en"])
        response = self.patch_json(
            "user_profile", {"preferred_languages": []}, **self.hdr
        )
        self.assertEqual(body(response)["preferred_languages"], [])
        response = self.patch_json(
            "user_profile", {"preferred_languages": None}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_languages"], [])

    def test_preferred_languages_bad_item(self) -> None:
        response = self.patch_json(
            "user_profile", {"preferred_languages": [""]}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages.0": ["This field may not be blank."]},
        )
        response = self.patch_json(
            "user_profile", {"preferred_languages": [{"x": 1}]}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages.0": ["Not a valid string."]},
        )

    def test_preferred_ui_language(self) -> None:
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": "FR"}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_ui_language"], "fr")
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": "xx"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_ui_language": ["Unsupported language code."]},
        )
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": "x" * 11}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "preferred_ui_language": [
                    "Ensure this field has no more than 10 characters."
                ]
            },
        )
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": None}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_ui_language": ["This field may not be null."]},
        )

    def test_preferred_ui_language_blank_clears_to_follow_browser(self) -> None:
        # The published API returned "" for a blank ``preferred_ui_language``
        # input ("automatic" in the settings page); null stayed an
        # error because the model field has no ``allow_null``.
        self.user.preferred_ui_language = "fr"
        self.user.save()
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": ""}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_ui_language"], "")
        self.user.refresh_from_db()
        self.assertEqual(self.user.preferred_ui_language, "")
        # Whitespace-only trims to blank in a text field, so it clears too.
        self.user.preferred_ui_language = "fr"
        self.user.save()
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": "   "}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.preferred_ui_language, "")
        # The exact body the settings page smoke test sent.
        self.user.language_filter_enabled = False
        self.user.save()
        response = self.patch_json(
            "user_profile",
            {
                "preferred_ui_language": "",
                "preferred_languages": ["en"],
                "language_filter_enabled": True,
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.preferred_ui_language, "")
        self.assertEqual(self.user.preferred_languages, ["en"])
        self.assertTrue(self.user.language_filter_enabled)

    def test_frontend_json_payload_shapes(self) -> None:
        # Every JSON shape the frontend writes to /auth/profile/:
        # SettingsPage (blank bio/social values), LanguageContext
        # (blank UI language, empty list), PrivacySettings and
        # AdultContentSettings (single-field patches).
        self.preset()
        response = self.patch_json(
            "user_profile",
            {
                "username": "contractuser",
                "email": "contractuser@example.com",
                "bio": "",
                "social_links": {"mal": "", "anilist": "someone", "website": ""},
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["bio"], "")
        self.assertEqual(body(response)["social_links"], {"anilist": "someone"})
        response = self.patch_json(
            "user_profile", {"preferred_languages": []}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_languages"], [])
        response = self.patch_json(
            "user_profile", {"language_filter_enabled": False}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertFalse(body(response)["language_filter_enabled"])
        response = self.patch_json(
            "user_profile",
            {"privacy_settings": {"library": "public", "friends": "friends"}},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(
            body(response)["privacy_settings"],
            {"library": "public", "friends": "friends"},
        )
        response = self.patch_json("user_profile", {"discoverable": True}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertTrue(body(response)["discoverable"])
        response = self.patch_json("user_profile", {"show_r18": "blur"}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["show_r18"], "blur")
        # Null images clear in JSON (the generated type allows null).
        response = self.patch_json(
            "user_profile", {"profile_pic": None, "banner": None}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertIsNone(body(response)["profile_pic"])
        self.assertIsNone(body(response)["banner"])

    def test_email_invalid_type_message(self) -> None:
        # The published email error replaces the generic text-field invalid message.
        values: list[Any] = [True, [], {}]
        for value in values:
            response = self.patch_json("user_profile", {"email": value}, **self.hdr)
            self.assertEqual(response.status_code, 400, value)
            self.assertEqual(
                body(response)["errors"],
                {"email": ["Enter a valid email address."]},
            )

    def test_char_prohibit_validators(self) -> None:
        # Text fields reject NUL and lone surrogates; accepting them
        # used to reach Postgres and fail with a 500.
        self.preset()
        response = self.patch_json("user_profile", {"bio": "bad\x00bio"}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"bio": ["Null characters are not allowed."]}
        )
        response = self.patch_json("user_profile", {"bio": "bad\ud800bio"}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"bio": ["Surrogate characters are not allowed: U+D800."]},
        )
        response = self.patch_json(
            "user_profile", {"username": "bad\x00name"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["username"],
            [
                (
                    "Enter a valid username. This value may contain only letters, "
                    "numbers, and @/./+/-/_ characters."
                ),
                "Null characters are not allowed.",
            ],
        )
        response = self.patch_json(
            "user_profile", {"social_links": {"mal": "x\x00y"}}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"social_links.mal": ["Null characters are not allowed."]},
        )
        response = self.patch_json(
            "user_profile", {"preferred_ui_language": "e\x00n"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_ui_language": ["Null characters are not allowed."]},
        )
        response = self.patch_json(
            "user_profile", {"preferred_languages": ["e\x00n"]}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages.0": ["Null characters are not allowed."]},
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.bio, "preset bio")

    def test_bio_and_booleans(self) -> None:
        response = self.patch_json("user_profile", {"bio": 42}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["bio"], "42")
        response = self.patch_json("user_profile", {"bio": None}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"bio": ["This field may not be null."]}
        )
        self.user.discoverable = False
        self.user.save()
        response = self.patch_json("user_profile", {"discoverable": "yes"}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertTrue(body(response)["discoverable"])
        response = self.patch_json(
            "user_profile", {"discoverable": "maybe"}, **self.hdr
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"discoverable": ["Must be a valid boolean."]}
        )
        response = self.patch_json("user_profile", {"discoverable": None}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"discoverable": ["This field may not be null."]}
        )

    def test_unknown_and_readonly_fields_ignored(self) -> None:
        response = self.patch_json(
            "user_profile", {"is_staff": True, "id": 12345, "bogus": 1}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertNotEqual(body(response)["id"], 12345)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)

    def test_image_json_values(self) -> None:
        msg = [
            "The submitted data was not a file. Check the encoding type on the form."
        ]
        for value in ("http://x/y.png", "", 123):
            response = self.patch_json(
                "user_profile", {"profile_pic": value}, **self.hdr
            )
            self.assertEqual(response.status_code, 400, value)
            self.assertEqual(body(response)["errors"]["profile_pic"], msg)
        self.preset()
        response = self.patch_json("user_profile", {"profile_pic": None}, **self.hdr)
        self.assertEqual(response.status_code, 200, body(response))
        self.assertIsNone(body(response)["profile_pic"])


class ProfileMultipartTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()
        self.hdr = token_header(self.user)

    def pic(self, name: str = "pic.png") -> SimpleUploadedFile:
        return SimpleUploadedFile(name, PNG, content_type="image/png")

    def test_frontend_style_patch_with_picture(self) -> None:
        # The SettingsPage sends object values as JSON strings in the
        # multipart body; the published API ignores the plain
        # ``social_links`` key (only dotted keys are parsed), so the
        # stored social links survive a picture upload untouched.
        self.user.social_links = {"mal": "preset"}
        self.user.save()
        response = self.multipart(
            "PATCH",
            "user_profile",
            {
                "username": "contractuser",
                "email": "contractuser@example.com",
                "bio": "multipart hi",
                "social_links": json.dumps({"mal": "jsonstring"}),
                "profile_pic": self.pic("frontpic.png"),
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        data = body(response)
        self.assertEqual(data["bio"], "multipart hi")
        self.assertTrue(
            data["profile_pic"].startswith(
                "http://testserver/media/profile_pics/frontpic"
            ),
            data["profile_pic"],
        )
        self.assertEqual(data["social_links"], {"mal": "preset"})

    def test_dotted_nested_keys(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {
                "social_links.mal": "dotted",
                "privacy_settings.library": "public",
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["social_links"], {"mal": "dotted"})
        self.assertEqual(body(response)["privacy_settings"], {"library": "public"})

    def test_non_image_rejected(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {
                "profile_pic": SimpleUploadedFile(
                    "x.txt", b"hello", content_type="text/plain"
                )
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["profile_pic"],
            [
                "Upload a valid image. The file you uploaded was either not an image or a corrupted image."
            ],
        )

    def test_picture_disallowed_extension(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {
                "profile_pic": SimpleUploadedFile(
                    "x.txt", PNG, content_type="text/plain"
                )
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        message = body(response)["errors"]["profile_pic"][0]
        self.assertTrue(
            message.startswith("File extension \u201ctxt\u201d is not allowed."),
            message,
        )

    def test_picture_null_string_rejected(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {"profile_pic": "null", "banner": self.pic("b.png")},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"]["profile_pic"],
            ["The submitted data was not a file. Check the encoding type on the form."],
        )

    def test_picture_empty_string_field_clears(self) -> None:
        # An empty text field for the image in multipart input is the
        # HTML "no file" representation: with allow_null it clears.
        self.user.profile_pic = "profile_pics/preset.png"
        self.user.save()
        response = self.multipart(
            "PATCH", "user_profile", {"profile_pic": ""}, **self.hdr
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertIsNone(body(response)["profile_pic"])

    def test_html_blank_choice_and_boolean_fields_are_skipped(self) -> None:
        # A blank choice/boolean field in a form body is read as an empty value
        # and skipped: the field is kept (retained),
        # unlike an absent boolean on a full HTML update, which
        # reads as False (see the PUT test below).
        self.user.privacy_settings = {"library": "public"}
        self.user.language_filter_enabled = False
        self.user.discoverable = False
        self.user.show_r18 = "yes"
        self.user.save()
        response = self.multipart(
            "PATCH",
            "user_profile",
            {
                "privacy_settings.library": "",
                "language_filter_enabled": "",
                "discoverable": "",
                "show_r18": "",
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["privacy_settings"], {})
        self.assertFalse(body(response)["language_filter_enabled"])
        self.assertFalse(body(response)["discoverable"])
        self.assertEqual(body(response)["show_r18"], "yes")
        # A present-but-blank boolean stays retained on a full HTML
        # update too, while the absent one still reads as False.
        self.user.language_filter_enabled = True
        self.user.discoverable = True
        self.user.save()
        response = self.multipart(
            "PUT",
            "user_profile",
            {
                "username": "contractuser",
                "email": "contractuser@example.com",
                "language_filter_enabled": "",
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertTrue(body(response)["language_filter_enabled"])
        self.assertFalse(body(response)["discoverable"])

    def test_html_preferred_ui_language_blank_with_picture(self) -> None:
        # The multipart shape auth.service sends when a file is
        # attached: blank text fields travel as empty strings.
        self.user.preferred_ui_language = "fr"
        self.user.save()
        response = self.multipart(
            "PATCH",
            "user_profile",
            {"preferred_ui_language": "", "profile_pic": self.pic("ui.png")},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_ui_language"], "")
        self.assertTrue(
            body(response)["profile_pic"].startswith(
                "http://testserver/media/profile_pics/ui"
            )
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.preferred_ui_language, "")

    def test_preferred_languages_repeated_and_bracket_keys(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {"preferred_languages": ["fr", "en"]},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_languages"], ["fr", "en"])
        response = self.multipart(
            "PATCH",
            "user_profile",
            {"preferred_languages[0]": "en", "preferred_languages[1]": "fr"},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["preferred_languages"], ["en", "fr"])

    def test_repeated_plain_keys_keep_last_value(self) -> None:
        # The published API read a repeated plain key from a QueryDict, whose .get returns the
        # last repeated value; only list fields collect every value.
        response = self.multipart(
            "PATCH",
            "user_profile",
            {
                "username": ["bad name!", "contractuser"],
                "bio": ["first", "second"],
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(body(response)["username"], "contractuser")
        self.assertEqual(body(response)["bio"], "second")

    def test_multipart_body_is_streamed_and_large_files_spill_to_disk(self) -> None:
        # The parser must consume the request stream,
        # never materializing request.body, and oversized uploads
        # must land in TemporaryFileUploadHandler's hands.
        from django.core.files.uploadedfile import TemporaryUploadedFile

        boundary = "----authTestBoundary1234"
        big = b"x" * (2_621_440 + 1024)
        encoded = encode_multipart(
            boundary,
            {
                "username": "contractuser",
                "profile_pic": SimpleUploadedFile(
                    "big.bin", big, content_type="application/octet-stream"
                ),
            },
        )
        request = RequestFactory().generic(
            "PATCH",
            "/",
            data=encoded,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        data = _parse_html_body(request)
        self.assertFalse(hasattr(request, "_body"))
        self.assertEqual(data["username"], "contractuser")
        uploaded = data["profile_pic"]
        self.assertIsInstance(uploaded, TemporaryUploadedFile)
        self.assertEqual(uploaded.size, len(big))
        uploaded.seek(0)
        self.assertEqual(uploaded.read(), big)
        uploaded.close()

    def test_preferred_languages_json_string_rejected(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {"preferred_languages": json.dumps(["fr", "en"])},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {"preferred_languages": ["Provide at least one supported language code."]},
        )

    def test_put_multipart_missing_booleans_become_false(self) -> None:
        response = self.multipart(
            "PUT",
            "user_profile",
            {
                "username": "contractuser",
                "email": "contractuser@example.com",
                "banner": self.pic("b.png"),
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertFalse(body(response)["language_filter_enabled"])
        self.assertFalse(body(response)["discoverable"])

    def test_patch_multipart_missing_booleans_retained(self) -> None:
        response = self.multipart(
            "PATCH",
            "user_profile",
            {"bio": "x", "banner": self.pic("b.png")},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertTrue(body(response)["language_filter_enabled"])
        self.assertTrue(body(response)["discoverable"])


class ChangePasswordTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()
        self.hdr = token_header(self.user)

    def test_success_rotates_tokens(self) -> None:
        old_key = ApiToken.objects.get(user=self.user).key
        response = self.post_json(
            "change_password",
            {
                "old_password": OLD,
                "new_password": STRONG,
                "new_password2": STRONG,
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 200, body(response))
        self.assertEqual(set(body(response)), {"token"})
        self.assertNotEqual(body(response)["token"], old_key)
        self.assertFalse(ApiToken.objects.filter(key=old_key).exists())
        self.assertTrue(
            ApiToken.objects.filter(
                key=body(response)["token"], user=self.user
            ).exists()
        )
        profile = self.client.get(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {old_key}"
        )
        self.assertEqual(profile.status_code, 401)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(STRONG))

    def test_wrong_old_password(self) -> None:
        response = self.post_json(
            "change_password",
            {"old_password": "nope", "new_password": "short", "new_password2": "short"},
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Old password is incorrect.",
                "code": "invalid",
                "errors": {"old_password": ["Old password is incorrect."]},
            },
        )

    def test_weak_new_password(self) -> None:
        response = self.post_json(
            "change_password",
            {
                "old_password": OLD,
                "new_password": "short",
                "new_password2": "short",
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "This password is too short. It must contain at least 8 characters.",
                "code": "invalid",
            },
        )

    def test_new_password_too_similar(self) -> None:
        response = self.post_json(
            "change_password",
            {
                "old_password": OLD,
                "new_password": "contractuser123!",
                "new_password2": "contractuser123!",
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "The password is too similar to the username.",
                "code": "invalid",
            },
        )

    def test_mismatch(self) -> None:
        response = self.post_json(
            "change_password",
            {
                "old_password": OLD,
                "new_password": STRONG,
                "new_password2": STRONG2,
            },
            **self.hdr,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "New password fields didn't match.",
                "code": "invalid",
                "errors": {"new_password": ["New password fields didn't match."]},
            },
        )

    def test_missing_fields(self) -> None:
        response = self.post_json("change_password", {}, **self.hdr)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "old_password": ["This field is required."],
                "new_password": ["This field is required."],
                "new_password2": ["This field is required."],
            },
        )

    def test_anonymous_401(self) -> None:
        response = self.post_json(
            "change_password",
            {"old_password": OLD, "new_password": STRONG, "new_password2": STRONG},
        )
        self.assertEqual(response.status_code, 401)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordResetTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def _forgot(self, email: str = "contractuser@example.com") -> Any:
        return self.post_json("forgot_password", {"email": email})

    def _reset(self, token: str, new: str = STRONG, new2: str | None = None) -> Any:
        return self.post_json(
            "reset_password",
            {
                "token": token,
                "new_password": new,
                "new_password2": new if new2 is None else new2,
            },
        )

    def _emailed_token(self, index: int = -1) -> str:
        from django.core import mail

        match = re.search(r"token=([\w\-]+)", str(mail.outbox[index].body))
        assert match is not None
        return match.group(1)

    def test_forgot_sends_single_outstanding_token(self) -> None:
        from django.core import mail
        from django.core.mail import EmailMultiAlternatives

        response = self._forgot()
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["contractuser@example.com"])
        first = self._emailed_token()
        stored = PasswordResetToken.objects.get(user=self.user)
        self.assertEqual(PasswordResetToken.hash_token(first), stored.token)
        message = cast(EmailMultiAlternatives, mail.outbox[0])
        html = str(next(c for c, m in message.alternatives if m == "text/html"))
        self.assertIn(first, html)

        cache.clear()
        response = self._forgot()
        self.assertEqual(response.status_code, 204)
        self.assertEqual(len(mail.outbox), 2)
        second = self._emailed_token()
        cache.clear()
        response = self._reset(first)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {"detail": "Invalid or expired reset token.", "code": "invalid"},
        )
        cache.clear()
        response = self._reset(second)
        self.assertEqual(response.status_code, 204)

    def test_forgot_unknown_and_case_variant_send_nothing(self) -> None:
        from django.core import mail

        self.assertEqual(self._forgot("nobody@example.com").status_code, 204)
        self.assertEqual(self._forgot("CONTRACTUSER@EXAMPLE.COM").status_code, 204)
        self.assertEqual(mail.outbox, [])

    def test_forgot_validation(self) -> None:
        response = self._forgot("not-an-email")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"email": ["Enter a valid email address."]}
        )
        cache.clear()
        response = self.post_json("forgot_password", {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"email": ["This field is required."]}
        )
        cache.clear()
        response = self._forgot("")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"], {"email": ["This field may not be blank."]}
        )

    def test_reset_success_burns_tokens_and_auth_tokens(self) -> None:
        token_header(self.user)
        self._forgot()
        cache.clear()
        raw = self._emailed_token()
        response = self._reset(raw)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(STRONG))
        self.assertFalse(ApiToken.objects.filter(user=self.user).exists())
        self.assertTrue(
            all(t.used for t in PasswordResetToken.objects.filter(user=self.user))
        )
        cache.clear()
        response = self._reset(raw, new=STRONG2)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(body(response)["detail"], "Invalid or expired reset token.")

    def test_reset_bad_and_expired_token_shared_body(self) -> None:
        response = self._reset("nope")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {"detail": "Invalid or expired reset token.", "code": "invalid"},
        )
        raw = "expired-token-value"
        token = PasswordResetToken.objects.create(
            user=self.user, token=PasswordResetToken.hash_token(raw)
        )
        PasswordResetToken.objects.filter(pk=token.pk).update(
            created_at=timezone.now() - timedelta(hours=25)
        )
        cache.clear()
        response = self._reset(raw)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(body(response)["detail"], "Invalid or expired reset token.")

    def test_reset_weak_password_does_not_burn_token(self) -> None:
        self._forgot()
        cache.clear()
        raw = self._emailed_token()
        response = self._reset(raw, new="short")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "This password is too short. It must contain at least 8 characters.",
                "code": "invalid",
            },
        )
        cache.clear()
        response = self._reset(raw)
        self.assertEqual(response.status_code, 204)

    def test_reset_mismatch(self) -> None:
        self._forgot()
        cache.clear()
        raw = self._emailed_token()
        response = self._reset(raw, new=STRONG, new2=STRONG2)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Password fields didn't match.",
                "code": "invalid",
                "errors": {"new_password": ["Password fields didn't match."]},
            },
        )

    def test_reset_missing_fields(self) -> None:
        response = self.post_json("reset_password", {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response)["errors"],
            {
                "token": ["This field is required."],
                "new_password": ["This field is required."],
                "new_password2": ["This field is required."],
            },
        )


class UserExistsTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def test_flags(self) -> None:
        cases = [
            ({}, {"username_exists": False, "email_exists": False}),
            (
                {"username": "contractuser"},
                {"username_exists": True, "email_exists": False},
            ),
            (
                {"username": "ContractUser"},
                {"username_exists": False, "email_exists": False},
            ),
            (
                {"email": "contractuser@example.com"},
                {"username_exists": False, "email_exists": True},
            ),
            (
                {"email": "contractuser@EXAMPLE.COM"},
                {"username_exists": False, "email_exists": False},
            ),
            (
                {"email": "ContractUser@example.com"},
                {"username_exists": False, "email_exists": False},
            ),
            (
                {"username": "", "email": ""},
                {"username_exists": False, "email_exists": False},
            ),
            (
                {"username": "contractuser", "email": "contractuser@example.com"},
                {"username_exists": True, "email_exists": True},
            ),
        ]
        for params, expected in cases:
            with self.subTest(params=params):
                response = self.client.get(url("user_exists"), params)
                self.assertEqual(response.status_code, 200, body(response))
                self.assertEqual(body(response), expected)

    def test_repeated_param_last_wins(self) -> None:
        response = self.client.get(
            url("user_exists") + "?username=nobody&username=contractuser"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            body(response), {"username_exists": True, "email_exists": False}
        )

    def test_invalid_email(self) -> None:
        response = self.client.get(url("user_exists"), {"email": "not-an-email"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Enter a valid email address.",
                "code": "invalid",
                "errors": {"email": ["Enter a valid email address."]},
            },
        )

    def test_nul_username_is_400(self) -> None:
        response = self.client.get(url("user_exists") + "?username=a%00")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {"username": ["Null characters are not allowed."]},
            },
        )
        # Trimming and blank handling are unchanged by the NUL check.
        cases = [
            (" contractuser ", True),
            ("", False),
            ("contractuser", True),
        ]
        for value, exists in cases:
            with self.subTest(username=value):
                response = self.client.get(url("user_exists"), {"username": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    body(response),
                    {"username_exists": exists, "email_exists": False},
                )

    def test_bad_token_header_401_valid_token_ok(self) -> None:
        response = self.client.get(
            url("user_exists"),
            {"username": "contractuser"},
            HTTP_AUTHORIZATION="Token deadbeef",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(body(response)["detail"], "Invalid token.")
        response = self.client.get(
            url("user_exists"),
            {"username": "contractuser"},
            HTTP_AUTHORIZATION=f"Token {token_key(self.user)}",
        )
        self.assertEqual(response.status_code, 200)


@contextmanager
def _throttle_rate(scope: str, value: str) -> Generator[None]:
    """Temporarily change one ``API_THROTTLE_RATES`` entry in place.

    Mutates the shared dict rather than using ``override_settings``: the
    throttle reads it per request, so both would work, but the in-place
    edit is what the earlier tests relied on and keeps this helper's
    behaviour unchanged.
    """
    from django.conf import settings

    rates: dict[str, str] = settings.API_THROTTLE_RATES
    old = rates[scope]
    rates[scope] = value
    try:
        yield
    finally:
        rates[scope] = old


class ThrottleTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def _login(self, **extra: Any) -> Any:
        return self.post_json(
            "login", {"username": "contractuser", "password": "wrong"}, **extra
        )

    def test_login_throttle_default_rate_and_retry_after(self) -> None:
        for _ in range(10):
            self.assertEqual(self._login().status_code, 401)
        response = self._login()
        self.assertEqual(response.status_code, 429)
        data = body(response)
        self.assertEqual(data["code"], "throttled")
        self.assertTrue(
            data["detail"].startswith("Request was throttled. Expected available in "),
            data,
        )
        retry = int(response.headers["Retry-After"])
        self.assertTrue(1 <= retry <= 60)

    def test_throttle_beats_validation_and_counts_failures(self) -> None:
        with _throttle_rate("login", "2/min"):
            self.assertEqual(self._login().status_code, 401)
            self.assertEqual(self._login().status_code, 401)
            response = self.client.post(
                url("login"), data="{bad json", content_type="application/json"
            )
            self.assertEqual(response.status_code, 429)
            self.assertEqual(body(response)["code"], "throttled")

    def test_throttle_per_ip_and_forwarded_for(self) -> None:
        with _throttle_rate("login", "1/min"):
            self.assertEqual(self._login().status_code, 401)
            self.assertEqual(self._login().status_code, 429)
            other_ip = self._login(HTTP_X_FORWARDED_FOR="203.0.113.9")
            self.assertEqual(other_ip.status_code, 401)
            # settings.NUM_PROXIES is unset: the whole X-Forwarded-For value is the
            # identity, so a chained header is yet another bucket.
            chained = self._login(HTTP_X_FORWARDED_FOR="203.0.113.9, 10.0.0.1")
            self.assertEqual(chained.status_code, 401)

    def test_authenticated_requests_skip_throttle(self) -> None:
        with _throttle_rate("login", "1/min"):
            self.assertEqual(self._login().status_code, 401)
            self.assertEqual(self._login().status_code, 429)
            response = self.post_json(
                "login",
                {"username": "contractuser", "password": OLD},
                **token_header(self.user),
            )
            self.assertEqual(response.status_code, 200, body(response))

    def test_register_throttle_rate_overridable(self) -> None:
        with _throttle_rate("register", "2/hour"):
            payload_data = {
                "username": "throttledreg",
                "email": "throttledreg@example.com",
                "password": STRONG,
                "password2": STRONG,
            }
            self.assertEqual(self.post_json("register", payload_data).status_code, 201)
            self.assertEqual(self.post_json("register", payload_data).status_code, 400)
            response = self.post_json("register", payload_data)
            self.assertEqual(response.status_code, 429)
            self.assertTrue(
                body(response)["detail"].startswith(
                    "Request was throttled. Expected available in "
                )
            )
            self.assertIn("Retry-After", response.headers)

    def test_password_reset_scope_shared_by_forgot_and_reset(self) -> None:
        with _throttle_rate("password_reset", "2/hour"):
            self.assertEqual(
                self.post_json(
                    "forgot_password", {"email": "contractuser@example.com"}
                ).status_code,
                204,
            )
            self.assertEqual(
                self.post_json(
                    "forgot_password", {"email": "contractuser@example.com"}
                ).status_code,
                204,
            )
            response = self.post_json(
                "reset_password",
                {"token": "x", "new_password": STRONG, "new_password2": STRONG},
            )
            self.assertEqual(response.status_code, 429)

    def test_user_exists_throttle(self) -> None:
        with _throttle_rate("user_exists", "2/min"):
            for _ in range(2):
                self.assertEqual(self.client.get(url("user_exists")).status_code, 200)
            response = self.client.get(url("user_exists"))
            self.assertEqual(response.status_code, 429)
            self.assertEqual(body(response)["code"], "throttled")

    def test_shared_throttle_instance_keeps_per_thread_state(self) -> None:
        # One ScopedAnonRateThrottle instance serves every request and
        # prod runs it on several gthreads: request A parked between
        # allow_request and wait() must not see request B's history,
        # however B's check interleaves on its own thread.
        throttle = ScopedAnonRateThrottle("login")
        factory = RequestFactory()
        now = time.time()
        seeded = {"10.0.0.1": now - 10, "10.0.0.2": now - 50}
        for ip, stamp in seeded.items():
            cache.set(f"throttle_login_{ip}", [stamp], 60)
        results: dict[str, Any] = {}
        a_checked = threading.Event()
        b_finished = threading.Event()

        def check(ip: str, label: str, after: Any, done: Any) -> None:
            try:
                if after is not None:
                    after.wait(timeout=5)
                request = factory.get("/", HTTP_X_FORWARDED_FOR=ip)
                results[f"{label}_allowed"] = throttle.allow_request(request)
                results[f"{label}_history"] = list(throttle.history)
                if done is not None:
                    done.set()
                    b_finished.wait(timeout=5)
                results[f"{label}_wait"] = throttle.wait()
            except Exception as exc:  # noqa: BLE001 -- any failure is surfaced by the asserts below
                results[f"{label}_error"] = exc

        thread_a = threading.Thread(
            target=check, args=("10.0.0.1", "a", None, a_checked)
        )
        thread_b = threading.Thread(
            target=check, args=("10.0.0.2", "b", a_checked, b_finished)
        )
        with _throttle_rate("login", "1/min"):
            thread_a.start()
            thread_b.start()
            thread_a.join(timeout=10)
            thread_b.join(timeout=10)
        self.assertFalse(thread_a.is_alive())
        self.assertFalse(thread_b.is_alive())
        self.assertEqual({k: v for k, v in results.items() if k.endswith("_error")}, {})
        self.assertIs(results["a_allowed"], False)
        self.assertIs(results["b_allowed"], False)
        self.assertEqual(results["a_history"], [seeded["10.0.0.1"]])
        self.assertEqual(results["b_history"], [seeded["10.0.0.2"]])
        self.assertAlmostEqual(results["a_wait"], 50, delta=2)
        self.assertAlmostEqual(results["b_wait"], 10, delta=2)


class MethodAndShapeTests(AuthClientMixin, TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = make_user()

    def test_wrong_methods_are_json_405(self) -> None:
        response = self.client.get(url("login"))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(
            body(response),
            {"detail": 'Method "GET" not allowed.', "code": "method_not_allowed"},
        )
        self.assertIn("POST", response.headers.get("Allow", ""))
        response = self.client.post(
            url("user_profile"), HTTP_AUTHORIZATION=f"Token {token_key(self.user)}"
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(body(response)["code"], "method_not_allowed")
        response = self.client.post(
            url("user_exists"), data=json.dumps({}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 405)

    def test_malformed_multipart_is_parse_error(self) -> None:
        # The published API wrapped Django's MultiPartParserError as a
        # parse error ("Multipart form parse error - ...").
        response = self.client.generic(
            "POST", url("login"), data=b"garbage", content_type="multipart/form-data"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "Multipart form parse error - Invalid boundary in multipart: None",
                "code": "parse_error",
            },
        )

    def test_non_object_body_is_invalid(self) -> None:
        # Characterization (accepted, pinned): a non-object body is
        # 400/invalid either way, but the published API detailed "Invalid data.
        # Expected a dictionary, but got list." while Ninja reports the
        # missing inner fields (the foundation's library-folders
        # precedent; the received type cannot be reconstructed there).
        response = self.client.post(
            url("login"), data=json.dumps([1, 2]), content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            body(response),
            {
                "detail": "This field is required.",
                "code": "invalid",
                "errors": {
                    "username": ["This field is required."],
                    "password": ["This field is required."],
                },
            },
        )
