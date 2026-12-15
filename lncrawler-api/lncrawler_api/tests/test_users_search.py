"""Characterization tests for GET /users/search/ (``users_search_list``).

Written against the DRF implementation and kept unchanged for the Ninja
port: exact status, body (including error texts and key order) and
headers for every input shape the frontend can produce. Both frontend
callers (``FriendsTab``, ``ReadingListDetail``) send a trimmed debounced
term as ``?q=<term>`` and only enable the query at >= 2 characters; the
server-side shapes below pin what happens around those calls too.
"""

from typing import Any

from django.test import Client, TestCase

from auth_app.models import CustomUser
from lncrawler_api.tests.helpers import payload

SEARCH = "/users/search/"
NOT_AUTHENTICATED = {
    "detail": "Authentication credentials were not provided.",
    "code": "not_authenticated",
}
SHORT_Q = {
    "detail": "q must be at least 2 characters.",
    "code": "invalid",
    "errors": {"q": ["q must be at least 2 characters."]},
}
NUL_Q = {
    "detail": "Null characters are not allowed.",
    "code": "invalid",
    "errors": {"q": ["Null characters are not allowed."]},
}


def _make_user(username: str, **fields: Any) -> CustomUser:
    return CustomUser.objects.create(
        username=username, email=f"{username}@example.com", **fields
    )


class UserSearchTests(TestCase):
    def setUp(self) -> None:
        self.seeker = _make_user("seeker")
        self.searchable = _make_user("searchable")
        _make_user("searchhidden", discoverable=False)
        _make_user("searchidle", is_active=False)
        _make_user("saruser")
        _make_user("s_ruser")
        self.picuser = _make_user("searchpic")
        self.picuser.profile_pic.name = "profile_pics/searchpic.jpg"
        self.picuser.save(update_fields=["profile_pic"])
        self.client.force_login(self.seeker)

    def _usernames(self, response: Any) -> list[str]:
        self.assertEqual(response.status_code, 200, payload(response))
        return [user["username"] for user in payload(response)]

    def test_missing_blank_and_whitespace_q_are_empty_200(self) -> None:
        for params in ({}, {"q": ""}, {"q": "   "}):
            with self.subTest(params=params):
                response = self.client.get(SEARCH, params)
                self.assertEqual(response.status_code, 200, payload(response))
                self.assertEqual(payload(response), [])

    def test_short_query_is_400_exact_body(self) -> None:
        for q in ("a", " a ", "a "):
            with self.subTest(q=q):
                response = self.client.get(SEARCH, {"q": q})
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), SHORT_Q)

    def test_frontend_replays_case_insensitive_trimmed_icontains(self) -> None:
        # The exact strings both callers send: a trimmed, >= 2-char term.
        self.assertIn(
            "searchable", self._usernames(self.client.get(SEARCH, {"q": "sear"}))
        )
        self.assertIn(
            "searchable", self._usernames(self.client.get(SEARCH, {"q": "SEAR"}))
        )
        # icontains (substring), not a prefix match.
        self.assertIn(
            "searchable", self._usernames(self.client.get(SEARCH, {"q": "earch"}))
        )
        # Query values are trimmed by the server as well.
        self.assertIn(
            "searchable",
            self._usernames(self.client.get(SEARCH, {"q": "  sear  "})),
        )
        # Inner whitespace is kept: it matches nobody.
        response = self.client.get(SEARCH, {"q": "sea r"})
        self.assertEqual(payload(response), [])

    def test_two_character_boundary_searches(self) -> None:
        usernames = self._usernames(self.client.get(SEARCH, {"q": "se"}))
        self.assertIn("searchable", usernames)

    def test_exclusions_self_nondiscoverable_and_exact_results(self) -> None:
        # The requesting user never appears, even when their own name matches.
        response = self.client.get(SEARCH, {"q": "seeker"})
        self.assertEqual(payload(response), [])
        # discoverable=False never appears, even on an exact match.
        response = self.client.get(SEARCH, {"q": "searchhidden"})
        self.assertEqual(payload(response), [])
        # "sear" matches searchable / searchidle (inactive: DRF does not
        # filter on is_active) / searchpic, in username order.
        self.assertEqual(
            self._usernames(self.client.get(SEARCH, {"q": "sear"})),
            ["searchable", "searchidle", "searchpic"],
        )

    def test_underscore_is_a_literal_character(self) -> None:
        # "s_r" must not act as a LIKE wildcard matching "saruser".
        self.assertEqual(
            self._usernames(self.client.get(SEARCH, {"q": "s_r"})), ["s_ruser"]
        )

    def test_long_query_has_no_length_cap(self) -> None:
        response = self.client.get(SEARCH, {"q": "x" * 5000})
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response), [])

    def test_unknown_params_are_ignored(self) -> None:
        response = self.client.get(SEARCH, {"q": "sear", "bogus": "1"})
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertIn("searchable", [u["username"] for u in payload(response)])

    def test_repeated_params_last_value_wins(self) -> None:
        ok = self.client.get(f"{SEARCH}?q=a&q=sear")
        self.assertEqual(ok.status_code, 200, payload(ok))
        short = self.client.get(f"{SEARCH}?q=sear&q=a")
        self.assertEqual(short.status_code, 400, payload(short))
        self.assertEqual(payload(short), SHORT_Q)
        blank_last = self.client.get(f"{SEARCH}?q=sear&q=")
        self.assertEqual(blank_last.status_code, 200, payload(blank_last))
        self.assertEqual(payload(blank_last), [])

    def test_nul_character_is_400_exact_body(self) -> None:
        for query in ("q=ab%00cd", "q=%00", "q=a%00"):
            with self.subTest(query=query):
                response = self.client.get(f"{SEARCH}?{query}")
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), NUL_Q)

    def test_compact_shape_key_order_and_profile_pic_url(self) -> None:
        response = self.client.get(SEARCH, {"q": "searchpic"})
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(
            body,
            [
                {
                    "id": self.picuser.id,
                    "username": "searchpic",
                    "profile_pic": (
                        "http://testserver/media/profile_pics/searchpic.jpg"
                    ),
                }
            ],
        )
        self.assertEqual(list(body[0]), ["id", "username", "profile_pic"])

        bare = payload(self.client.get(SEARCH, {"q": "searchable"}))
        self.assertEqual(bare[0]["profile_pic"], None)
        self.assertEqual(list(bare[0]), ["id", "username", "profile_pic"])

    def test_anonymous_is_401_with_www_authenticate(self) -> None:
        anon = Client()
        response = anon.get(SEARCH, {"q": "sear"})
        self.assertEqual(response.status_code, 401, payload(response))
        self.assertEqual(payload(response), NOT_AUTHENTICATED)
        self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_token_auth_and_invalid_token(self) -> None:
        from rest_framework.authtoken.models import Token

        token = Token.objects.create(user=self.seeker)
        anon = Client()
        ok = anon.get(SEARCH, {"q": "sear"}, HTTP_AUTHORIZATION=f"Token {token.key}")
        self.assertEqual(ok.status_code, 200, payload(ok))

        bad = anon.get(SEARCH, {"q": "sear"}, HTTP_AUTHORIZATION="Token deadbeef")
        self.assertEqual(bad.status_code, 401, payload(bad))
        self.assertEqual(
            payload(bad),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )
        self.assertEqual(bad.headers["WWW-Authenticate"], "Token")

    def test_wrong_methods_are_405_json_with_allow(self) -> None:
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    SEARCH, data="{}", content_type="application/json"
                )
                self.assertEqual(response.status_code, 405, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": f'Method "{method.upper()}" not allowed.',
                        "code": "method_not_allowed",
                    },
                )
                self.assertIn("GET", response.headers["Allow"])
        head = self.client.head(SEARCH)
        self.assertEqual(head.status_code, 405)
        self.assertIn("GET", head.headers["Allow"])


class UserSearchOrderingAndLimitTests(TestCase):
    def setUp(self) -> None:
        self.client.force_login(_make_user("ordowner"))

    def test_results_are_ordered_by_username_not_creation(self) -> None:
        for username in ("matchzulu", "matchalpha", "matchmike"):
            _make_user(username)
        response = self.client.get(SEARCH, {"q": "match"})
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(
            [user["username"] for user in payload(response)],
            ["matchalpha", "matchmike", "matchzulu"],
        )

    def test_result_limit_is_20_first_in_username_order(self) -> None:
        CustomUser.objects.bulk_create(
            [
                CustomUser(username=f"limited{number:02d}", email=f"l{number}@e.com")
                for number in range(24, -1, -1)
            ]
        )
        response = self.client.get(SEARCH, {"q": "limited"})
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(
            [user["username"] for user in payload(response)],
            [f"limited{number:02d}" for number in range(20)],
        )
