"""Tests for account and password flows."""

import json
import re

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from auth_app.models import PasswordResetToken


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
            reverse("forgot_password"),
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
        self.api = APIClient()
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="contractuser",
            email="contractuser@example.com",
            password="OldStr0ng!Pass1",
        )

    def test_register_returns_token_and_user(self) -> None:
        response = self.api.post(
            reverse("register"),
            {
                "username": "newuser",
                "email": "newuser@example.com",
                "password": "Str0ng!Passw0rd",
                "password2": "Str0ng!Passw0rd",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(set(response.json()), {"token", "user"})
        self.assertTrue(response.json()["token"])
        self.assertEqual(response.json()["user"]["username"], "newuser")

    def test_login_returns_token_and_user(self) -> None:
        response = self.api.post(
            reverse("login"),
            {"username": "contractuser", "password": "OldStr0ng!Pass1"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"token", "user"})
        self.assertEqual(response.json()["user"]["username"], "contractuser")

    def test_logout_returns_204_and_revokes_token(self) -> None:
        token = Token.objects.create(user=self.user)
        self.api.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        response = self.api.post(reverse("logout"))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(Token.objects.filter(user=self.user).exists())

    def test_change_password_returns_new_token_only(self) -> None:
        self.api.force_authenticate(self.user)
        response = self.api.post(
            reverse("change_password"),
            {
                "old_password": "OldStr0ng!Pass1",
                "new_password": "NewStr0ng!Pass2",
                "new_password2": "NewStr0ng!Pass2",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"token"})
        self.assertTrue(
            Token.objects.filter(key=response.json()["token"], user=self.user).exists()
        )

    def test_reset_password_returns_204(self) -> None:
        raw_reset_value = "raw-reset-value-for-test"
        PasswordResetToken.objects.create(
            user=self.user, token=PasswordResetToken.hash_token(raw_reset_value)
        )
        response = self.api.post(
            reverse("reset_password"),
            {
                "token": raw_reset_value,
                "new_password": "NewStr0ng!Pass2",
                "new_password2": "NewStr0ng!Pass2",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewStr0ng!Pass2"))

    def test_user_exists_returns_flags(self) -> None:
        response = self.api.get(reverse("user_exists"), {"username": "contractuser"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"username_exists": True, "email_exists": False}
        )

    def test_csrf_token_returns_204_and_sets_cookie(self) -> None:
        response = self.api.get(reverse("csrf_token"))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("csrftoken", response.cookies)
