"""GET / is the last DRF route: the DefaultRouter root, authenticated by ``ApiTokenAuthentication``.

A bad ``Token`` header is a 401 with the bytes DRF always sent and ``WWW-Authenticate: Token``.
A valid ``ApiToken`` and no header are both a 200 with an empty object.
"""

from django.test import TestCase

from auth_app.models import ApiToken, CustomUser


class ApiRootAuthTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(
            username="rootowner", email="root@example.com", password="pw12345!"
        )

    def test_bad_token_is_401_with_drf_bytes(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION="Token xxx")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["WWW-Authenticate"], "Token")
        self.assertEqual(
            response.content,
            b'{"detail":"Invalid token.","code":"authentication_failed"}',
        )

    def test_valid_token_is_200_empty_object(self) -> None:
        token = ApiToken.objects.create(user=self.user)

        response = self.client.get("/", HTTP_AUTHORIZATION=f"Token {token.key}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {})

    def test_no_header_is_200_empty_object(self) -> None:
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {})
