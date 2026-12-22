"""Contract tests for POST /report-error/ (the browser error reporter).

Characterized against the published API first (same status codes,
parsed bodies, log records and rate-limit behaviour), then ported to
Django Ninja unchanged except where a test says otherwise: Ninja parses
the JSON body before the view runs, so malformed JSON is a client
error instead of the sink's old swallow-to-generic.

The endpoint is fully public by design (it must work before login), so
every auth shape -- anonymous, session, token, garbage token -- is a
success. Noise (bots, extensions, ignorable messages) is dropped before
the per-IP rate limit is counted, and oversized fields are truncated,
never rejected.
"""

import json
import logging
import time
from typing import Any, cast

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase

from auth_app.models import ApiToken

URL = "/report-error/"


def ip_key(ip: str = "127.0.0.1") -> str:
    # hit_fixed_window keys counts by aligned hour bucket on dev.
    return f"report-error:{ip}:{int(time.time() // 3600)}"


def body(response: Any) -> Any:
    return json.loads(response.content.decode())


def details_of(record: logging.LogRecord) -> str:
    # github_details is attached via logging ``extra``; LogRecord has no
    # such attribute statically (cf. test_github_issues).
    return cast(str, getattr(record, "github_details", ""))


class ReportErrorContractTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        # raise_request_exception=False so the pre-port 500s (non-object
        # body) are observable as responses, not test errors.
        self.client = Client(raise_request_exception=False)

    def post(self, payload: Any, **extra: Any) -> Any:
        return self.client.post(
            URL, data=json.dumps(payload), content_type="application/json", **extra
        )

    def post_raw(self, raw: Any, **extra: Any) -> Any:
        return self.client.post(URL, data=raw, content_type="application/json", **extra)

    def test_success_204_empty_and_logs_with_query_stripped(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post(
                {
                    "message": "boom",
                    "stack": "at x",
                    "url": "http://api/novels/1?token=secret",
                    "context": "GET /novels/1",
                }
            )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(cm.records[-1].getMessage(), "Frontend error: boom")
        details = details_of(cm.records[-1])
        self.assertEqual(
            details, "url=http://api/novels/1\ncontext=GET /novels/1\n\nat x"
        )
        self.assertNotIn("secret", details)
        self.assertTrue(getattr(cm.records[-1], "github_fingerprint", None))

    def test_missing_fields_default_message_and_empty_others(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post({})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            cm.records[-1].getMessage(), "Frontend error: Unknown frontend error"
        )
        self.assertEqual(details_of(cm.records[-1]), "url=\ncontext=\n\n")

    def test_blank_message_is_not_the_default(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post({"message": ""})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(cm.records[-1].getMessage(), "Frontend error: ")

    def test_missing_message_keeps_other_fields(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post({"stack": "at y", "url": "/u", "context": "c"})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            cm.records[-1].getMessage(), "Frontend error: Unknown frontend error"
        )
        self.assertEqual(details_of(cm.records[-1]), "url=/u\ncontext=c\n\nat y")

    def test_whitespace_is_preserved(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post({"message": "  boom  ", "stack": "  at x  "})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(cm.records[-1].getMessage(), "Frontend error:   boom  ")
        self.assertTrue(details_of(cm.records[-1]).endswith("\n\n  at x  "))

    def test_oversized_fields_are_truncated_not_rejected(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post(
                {
                    "message": "m" * 3000,
                    "stack": "s" * 9000,
                    "url": "u" * 600 + "?token=1",
                    "context": "c" * 900,
                }
            )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(cm.records[-1].getMessage(), "Frontend error: " + "m" * 2000)
        url_line, context_line, _blank, stack = details_of(cm.records[-1]).split(
            "\n", 3
        )
        self.assertEqual(url_line, "url=" + "u" * 500)
        self.assertEqual(context_line, "context=" + "c" * 500)
        self.assertEqual(stack, "s" * 5000)

    def test_extra_fields_are_ignored(self) -> None:
        with self.assertLogs("frontend", level="ERROR"):
            response = self.post({"message": "boom", "something_else": {"deep": 1}})
        self.assertEqual(response.status_code, 204)

    def test_duplicate_json_keys_last_wins(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post_raw('{"message": "first", "message": "second"}')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(cm.records[-1].getMessage(), "Frontend error: second")

    def test_wrong_type_values_are_stringified(self) -> None:
        # The published view did str(payload.get(...)) on whatever JSON value
        # arrived; a misshapen beacon still files a (stringified) report.
        cases = [
            (123, "123"),
            (1.5, "1.5"),
            (True, "True"),
            (None, "None"),
            (["a", 2], "['a', 2]"),
            ({"a": 1}, "{'a': 1}"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                cache.clear()
                with self.assertLogs("frontend", level="ERROR") as cm:
                    response = self.post({"message": value})
                self.assertEqual(
                    response.status_code,
                    204,
                    body(response) if response.content else "",
                )
                self.assertEqual(
                    cm.records[-1].getMessage(), f"Frontend error: {expected}"
                )
        # The stringification applies to the other fields too.
        cache.clear()
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.post(
                {"message": "boom", "stack": 7, "url": None, "context": ["x"]}
            )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(details_of(cm.records[-1]), "url=None\ncontext=['x']\n\n7")

    def test_empty_body_logs_the_generic_error(self) -> None:
        with self.assertLogs("frontend", level="ERROR") as cm:
            response = self.client.post(URL, data=b"", content_type="application/json")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            cm.records[-1].getMessage(), "Frontend error: Unknown frontend error"
        )
        self.assertEqual(cache.get(ip_key()), 1)

    def test_malformed_json(self) -> None:
        # Published API: the raw-body parse failure was swallowed to {} (generic
        # log, counted). Ninja: the body parser rejects it up front.
        response = self.post_raw("{not json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            body(response),
            {
                "detail": "JSON parse error - Expecting property name enclosed in "
                "double quotes: line 1 column 2 (char 1)",
                "code": "parse_error",
            },
        )
        self.assertEqual(cache.get(ip_key()), None)

    def test_non_object_body(self) -> None:
        # Published API: payload.get on a list/str/int/... raised AttributeError
        # -> 500 (the malformed-JSON fallback to {} never got there).
        # Ninja's Schema (from_attributes) reads a non-mapping body as
        # all-defaults, so it now falls back to the generic report --
        # the sink's intended swallow, minus the crash.
        for payload in ([1, 2], "hi", 42, None, True):
            with self.subTest(payload=payload):
                cache.clear()
                with self.assertLogs("frontend", level="ERROR") as cm:
                    response = self.post(payload)
                self.assertEqual(response.status_code, 204, response.content)
                self.assertEqual(
                    cm.records[-1].getMessage(),
                    "Frontend error: Unknown frontend error",
                )
                self.assertEqual(cache.get(ip_key()), 1)

    def test_non_json_content_types_with_json_body_are_accepted(self) -> None:
        for content_type in ("text/plain", "application/octet-stream"):
            with self.subTest(content_type=content_type):
                cache.clear()
                with self.assertLogs("frontend", level="ERROR") as cm:
                    response = self.client.post(
                        URL,
                        data=json.dumps({"message": "plainboom"}),
                        content_type=content_type,
                    )
                self.assertEqual(response.status_code, 204)
                self.assertEqual(
                    cm.records[-1].getMessage(), "Frontend error: plainboom"
                )

    def test_form_encoded_body(self) -> None:
        # Published API: the urlencoded string is not JSON, so it fell back to the
        # generic error. Ninja: the body is not parseable JSON -> 400.
        response = self.client.post(URL, data={"message": "formboom"})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(body(response)["code"], "parse_error")
        self.assertEqual(cache.get(ip_key()), None)

    def test_public_auth_matrix(self) -> None:
        # No credentials at all (the pre-login beacon case).
        with self.assertLogs("frontend", level="ERROR"):
            self.assertEqual(self.post({"message": "anon"}).status_code, 204)

        user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="reporter", email="r@example.com", password="pw12345!"
        )
        token = ApiToken.objects.create(user=user)

        # A garbage or foreign-scheme Authorization header is ignored:
        # the published view never authenticated the caller.
        for header in (f"Token {token.key}", "Token deadbeef", "Bearer xyz", "Token"):
            with self.subTest(header=header):
                cache.clear()
                with self.assertLogs("frontend", level="ERROR"):
                    response = self.post(
                        {"message": "with header"}, HTTP_AUTHORIZATION=header
                    )
                self.assertEqual(response.status_code, 204)

        # A session login without any CSRF token also reports fine.
        cache.clear()
        session_client = Client(enforce_csrf_checks=True, raise_request_exception=False)
        session_client.force_login(user)
        with self.assertLogs("frontend", level="ERROR"):
            response = session_client.post(
                URL,
                data=json.dumps({"message": "session boom"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 204)

    def test_wrong_methods_are_the_json_405_with_allow(self) -> None:
        for method in ("get", "put", "patch", "delete"):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                response = (
                    call(URL)
                    if method == "get"
                    else call(URL, data="{}", content_type="application/json")
                )
                self.assertEqual(response.status_code, 405, response.content)
                self.assertEqual(
                    body(response),
                    {
                        "detail": f'Method "{method.upper()}" not allowed.',
                        "code": "method_not_allowed",
                    },
                )
                self.assertIn("POST", response.headers["Allow"])
        head = self.client.head(URL)
        self.assertEqual(head.status_code, 405)
        self.assertIn("POST", head.headers["Allow"])
        self.assertEqual(cache.get(ip_key()), None)

    def test_options_method(self) -> None:
        # The published API answered OPTIONS with its metadata document (200). Ninja
        # (like the library-folders port) answers the JSON 405.
        response = self.client.options(URL)
        self.assertEqual(response.status_code, 405, response.content)
        self.assertEqual(
            body(response),
            {"detail": 'Method "OPTIONS" not allowed.', "code": "method_not_allowed"},
        )
        self.assertIn("POST", response.headers["Allow"])

    def test_missing_trailing_slash_redirects(self) -> None:
        response = self.client.post(
            "/report-error",
            data=json.dumps({"message": "slashboom"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers["Location"], "/report-error/")

    def test_rate_limit_30_per_ip_then_429(self) -> None:
        with self.assertLogs("frontend", level="ERROR"):
            for i in range(30):
                response = self.post({"message": f"real {i}"})
                self.assertEqual(response.status_code, 204, i)
            throttled = self.post({"message": "one too many"})
        self.assertEqual(throttled.status_code, 429, throttled.content)
        self.assertEqual(
            body(throttled), {"detail": "rate limited", "code": "throttled"}
        )
        # The published API raised a rate-limit error ("rate limited") with no wait, so
        # it sent no Retry-After; that is preserved exactly.
        self.assertNotIn("Retry-After", throttled.headers)
        # Further real reports keep throttling (and keep counting).
        self.assertEqual(self.post({"message": "still too many"}).status_code, 429)

    def test_rate_limit_is_per_ip_and_uses_first_forwarded_for(self) -> None:
        with self.assertLogs("frontend", level="ERROR"):
            for i in range(31):
                self.post(
                    {"message": f"from one ip {i}"},
                    HTTP_X_FORWARDED_FOR="1.2.3.4, 5.6.7.8",
                )
            # The saturated bucket does not block another IP...
            other = self.post({"message": "other ip"}, HTTP_X_FORWARDED_FOR="9.9.9.9")
            # ...nor the direct (127.0.0.1) bucket...
            direct = self.post({"message": "direct"})
            # ...while the same first XFF entry is still saturated.
            saturated = self.post(
                {"message": "same ip again"}, HTTP_X_FORWARDED_FOR="1.2.3.4"
            )
        self.assertEqual(other.status_code, 204)
        self.assertEqual(direct.status_code, 204)
        self.assertEqual(saturated.status_code, 429)
        self.assertEqual(cache.get(ip_key("1.2.3.4")), 32)
        self.assertEqual(cache.get(ip_key("9.9.9.9")), 1)

    def test_noise_is_filtered_before_counting_and_logging(self) -> None:
        noise_cases = [
            ({"message": "Failed to fetch"}, {}),
            ({"message": "window.ethereum is undefined"}, {}),
            (
                {
                    "message": "ext boom",
                    "stack": "    at h (chrome-extension://a/s.js:1:1)",
                },
                {},
            ),
            (
                {"message": "injected", "stack": "@https://example.com/page:1:1"},
                {},
            ),
            ({"message": "botty"}, {"headers": {"user-agent": "Googlebot/2.1"}}),
            ({"message": "botty"}, {"headers": {"x-render-seo": "1"}}),
        ]
        for payload, extra in noise_cases:
            with self.subTest(payload=payload, extra=extra):
                cache.clear()
                for _ in range(35):
                    with self.assertNoLogs("frontend", level="ERROR"):
                        response = self.post(payload, **extra)
                    self.assertEqual(response.status_code, 204)
                self.assertEqual(cache.get(ip_key()), None)
                # The flood consumed no budget: a real report still goes
                # through as the first counted request.
                with self.assertLogs("frontend", level="ERROR"):
                    real = self.post({"message": "real after noise"})
                self.assertEqual(real.status_code, 204)
                self.assertEqual(cache.get(ip_key()), 1)

    def test_noise_still_204_when_the_ip_is_already_throttled(self) -> None:
        with self.assertLogs("frontend", level="ERROR"):
            for i in range(30):
                self.assertEqual(self.post({"message": f"real {i}"}).status_code, 204)
        # Filtered noise never reaches the counter/throttle check.
        with self.assertNoLogs("frontend", level="ERROR"):
            noise = self.post({"message": "Failed to fetch"})
        self.assertEqual(noise.status_code, 204)
        self.assertEqual(self.post({"message": "real 31"}).status_code, 429)

    def test_fingerprint_ignores_the_url_query_string(self) -> None:
        def fingerprint(url: str) -> Any:
            cache.clear()
            with self.assertLogs("frontend", level="ERROR") as cm:
                self.post({"message": "boom", "url": url, "context": "ctx"})
            return getattr(cm.records[-1], "github_fingerprint", None)

        self.assertEqual(
            fingerprint("http://api/n/1?token=secret"), fingerprint("http://api/n/1")
        )
        self.assertNotEqual(
            fingerprint("http://api/n/2"), fingerprint("http://api/n/1")
        )
