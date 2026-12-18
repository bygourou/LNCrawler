"""Tests for account and password flows."""

import json
import re
from typing import Any

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from auth_app.models import ApiToken, PasswordResetToken


def _body(response: Any) -> Any:
    return response.json()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ForgotPasswordEmailTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="resetuser", email="reset@example.com", password="pw12345!"
        )

    def test_forgot_password_sends_reset_link(self) -> None:
        from django.core import mail

        from auth_app.models import PasswordResetToken

        response = self.client.post(
            reverse("api:forgot_password"),
            data=json.dumps({"email": self.user.email}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.user.email])

        token = PasswordResetToken.objects.get(user=self.user)
        # Only the hash is stored; the email carries the raw token, so verify
        # the emailed link hashes back to the stored row.
        match = re.search(r"token=([\w\-]+)", str(message.body))
        assert match is not None
        raw = match.group(1)
        self.assertEqual(PasswordResetToken.hash_token(raw), token.token)
        # The locmem backend stores an EmailMultiAlternatives, which carries the
        # html part in ``alternatives``; plain EmailMessage has no such attribute.
        alternatives = getattr(message, "alternatives", [])
        html = next(content for content, mime in alternatives if mime == "text/html")
        self.assertIn(raw, html)


class AuthResponseContractTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="contractuser",
            email="contractuser@example.com",
            password="OldStr0ng!Pass1",
        )

    def _post(self, name: str, data: dict[str, Any], **extra: Any) -> Any:
        return self.client.post(
            reverse(f"api:{name}"),
            data=json.dumps(data),
            content_type="application/json",
            **extra,
        )

    def test_register_returns_token_and_user(self) -> None:
        response = self._post(
            "register",
            {
                "username": "newuser",
                "email": "newuser@example.com",
                "password": "Str0ng!Passw0rd",
                "password2": "Str0ng!Passw0rd",
            },
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(set(_body(response)), {"token", "user"})
        self.assertTrue(_body(response)["token"])
        self.assertEqual(_body(response)["user"]["username"], "newuser")

    def test_login_returns_token_and_user(self) -> None:
        response = self._post(
            "login",
            {"username": "contractuser", "password": "OldStr0ng!Pass1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(_body(response)), {"token", "user"})
        self.assertEqual(_body(response)["user"]["username"], "contractuser")

    def test_logout_returns_204_and_revokes_token(self) -> None:
        token = ApiToken.objects.create(user=self.user)
        response = self.client.post(
            reverse("api:logout"),
            HTTP_AUTHORIZATION=f"Token {token.key}",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(ApiToken.objects.filter(user=self.user).exists())

    def test_change_password_returns_new_token_only(self) -> None:
        token = ApiToken.objects.create(user=self.user)
        response = self._post(
            "change_password",
            {
                "old_password": "OldStr0ng!Pass1",
                "new_password": "NewStr0ng!Pass2",
                "new_password2": "NewStr0ng!Pass2",
            },
            HTTP_AUTHORIZATION=f"Token {token.key}",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(_body(response)), {"token"})
        self.assertTrue(
            ApiToken.objects.filter(
                key=_body(response)["token"], user=self.user
            ).exists()
        )

    def test_reset_password_returns_204(self) -> None:
        raw_reset_value = "raw-reset-value-for-test"
        PasswordResetToken.objects.create(
            user=self.user, token=PasswordResetToken.hash_token(raw_reset_value)
        )
        response = self._post(
            "reset_password",
            {
                "token": raw_reset_value,
                "new_password": "NewStr0ng!Pass2",
                "new_password2": "NewStr0ng!Pass2",
            },
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewStr0ng!Pass2"))

    def test_user_exists_returns_flags(self) -> None:
        response = self.client.get(
            reverse("api:user_exists"), {"username": "contractuser"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            _body(response), {"username_exists": True, "email_exists": False}
        )

    def test_csrf_token_returns_204_and_sets_cookie(self) -> None:
        response = self.client.get(reverse("csrf_token"))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("csrftoken", response.cookies)
