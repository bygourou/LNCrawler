"""The source query parameters, pinned literally and checked over HTTP.

Each case is a query string with its outcome, captured before the ``Query[...]`` schemas replaced
the hand-written parsers. An invalid query must answer 400 with the exact status, Content-Type
and body bytes. A valid one must give the view exactly the pinned value: the validated parameters are
spied on as Ninja hands them to the view. The novel of these requests does not exist, so the view
answers 404 and reads no file on disk.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest import mock
from urllib.parse import urlencode

from django.test import TestCase
from django.urls import reverse
from ninja.operation import Operation

Pairs = list[tuple[str, str]]
Outcome = tuple[Any, ...]

CHAPTER_CASES: list[tuple[Pairs, Outcome]] = [
    ([], ("valid", ["", None])),
    ([("search", "  abc  ")], ("valid", ["abc", None])),
    ([("search", "   ")], ("valid", ["", None])),
    ([("search", "")], ("valid", ["", None])),
    (
        [("search", "a\x00b")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Null characters are not allowed.", "code": "invalid", "errors": {"search": ["Null characters are not allowed."]}}',
        ),
    ),
    ([("search", "first"), ("search", "last")], ("valid", ["last", None])),
    ([("around", "12")], ("valid", ["", 12])),
    ([("around", "12.0")], ("valid", ["", 12])),
    ([("around", " 5 ")], ("valid", ["", 5])),
    ([("around", "1_000")], ("valid", ["", 1000])),
    ([("around", "")], ("valid", ["", None])),
    (
        [("around", "1e3")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "A valid integer is required.", "code": "invalid", "errors": {"around": ["A valid integer is required."]}}',
        ),
    ),
    (
        [("around", "0")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Ensure this value is greater than or equal to 1.", "code": "invalid", "errors": {"around": ["Ensure this value is greater than or equal to 1."]}}',
        ),
    ),
    (
        [("around", "-1")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Ensure this value is greater than or equal to 1.", "code": "invalid", "errors": {"around": ["Ensure this value is greater than or equal to 1."]}}',
        ),
    ),
    ([("around", "9223372036854775807")], ("valid", ["", 9223372036854775807])),
    (
        [("around", "9223372036854775808")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Ensure this value is less than or equal to 9223372036854775807.", "code": "invalid", "errors": {"around": ["Ensure this value is less than or equal to 9223372036854775807."]}}',
        ),
    ),
    (
        [
            (
                "around",
                "11111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111",
            )
        ],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "String value too large.", "code": "invalid", "errors": {"around": ["String value too large."]}}',
        ),
    ),
    (
        [("search", "a\x00"), ("around", "zz")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Null characters are not allowed.", "code": "invalid", "errors": {"search": ["Null characters are not allowed."], "around": ["A valid integer is required."]}}',
        ),
    ),
    ([("search", "ok"), ("around", "3")], ("valid", ["ok", 3])),
    (
        [("around", " ")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "A valid integer is required.", "code": "invalid", "errors": {"around": ["A valid integer is required."]}}',
        ),
    ),
    (
        [("around", "\t")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "A valid integer is required.", "code": "invalid", "errors": {"around": ["A valid integer is required."]}}',
        ),
    ),
    ([("search", "李 ✨"), ("around", "7")], ("valid", ["李 ✨", 7])),
    ([("search", "Été 二")], ("valid", ["Été 二", None])),
    ([("search", "\xa0")], ("valid", ["", None])),
]

SOURCE_DETAIL_CASES: list[tuple[Pairs, Outcome]] = [
    ([], ("valid", [])),
    ([("languages", "")], ("valid", [])),
    ([("languages", "en,fr")], ("valid", ["en", "fr"])),
    ([("languages", "en"), ("languages", "fr,en")], ("valid", ["en", "fr"])),
    ([("languages", " en ")], ("valid", ["en"])),
    (
        [("languages", "en, xx")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Unsupported language: xx.", "code": "invalid", "errors": {"languages": ["Unsupported language: xx."]}}',
        ),
    ),
    (
        [("languages", "zz")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Unsupported language: zz.", "code": "invalid", "errors": {"languages": ["Unsupported language: zz."]}}',
        ),
    ),
    (
        [("languages", "en\x00")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "Null characters are not allowed.", "code": "invalid", "errors": {"languages.0": ["Null characters are not allowed."]}}',
        ),
    ),
    ([("languages", "EN")], ("valid", ["en"])),
    ([("languages", "En,FR")], ("valid", ["en", "fr"])),
    ([("languages", "")], ("valid", [])),
    ([("languages", ""), ("languages", "")], ("valid", [])),
    ([("languages", ""), ("languages", "en")], ("valid", ["en"])),
    ([("languages", "en"), ("languages", "")], ("valid", ["en"])),
    ([("languages", "en,"), ("languages", "fr")], ("valid", ["en", "fr"])),
]

EPUB_CASES: list[tuple[Pairs, Outcome]] = [
    ([], ("valid", None)),
    ([("volume", "3")], ("valid", 3)),
    ([("volume", "2.0")], ("valid", 2)),
    ([("volume", "")], ("valid", None)),
    ([("volume", "-1")], ("valid", -1)),
    (
        [("volume", "abc")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "A valid integer is required.", "code": "invalid", "errors": {"volume": ["A valid integer is required."]}}',
        ),
    ),
    (
        [
            (
                "volume",
                "11111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111",
            )
        ],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "String value too large.", "code": "invalid", "errors": {"volume": ["String value too large."]}}',
        ),
    ),
    (
        [("volume", "5"), ("volume", "x")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "A valid integer is required.", "code": "invalid", "errors": {"volume": ["A valid integer is required."]}}',
        ),
    ),
    (
        [("volume", " ")],
        (
            "invalid",
            400,
            "application/json",
            '{"detail": "A valid integer is required.", "code": "invalid", "errors": {"volume": ["A valid integer is required."]}}',
        ),
    ),
    ([("volume", "")], ("valid", None)),
    ([("search", "李")], ("valid", None)),
]


@contextmanager
def _captured_params() -> Generator[dict[str, Any]]:
    """The validated ``Query[...]`` values a route's view receives.

    Ninja resolves every parameter in ``Operation._get_values`` before the view runs (and before the
    novel lookup), so the spy records that result and hands it back unchanged.
    """
    captured: dict[str, Any] = {}
    original = Operation._get_values

    def spy(self: Operation, *args: Any, **kwargs: Any) -> Any:
        values = original(self, *args, **kwargs)
        captured.update(values)
        return values

    with mock.patch.object(Operation, "_get_values", spy):
        yield captured


def _received(route: str, captured: dict[str, Any]) -> Any:
    """The parsed value a case table pins, read from the parameters the view received."""
    params = captured["params"]
    if route == "api:novel_chapters_by_source":
        return [params.search, params.around]
    if route == "api:source_detail":
        return params.languages
    return params.volume


class SourceQueryOutcomeTests(TestCase):
    def _get(self, route: str, pairs: Pairs) -> Any:
        url = reverse(
            route,
            kwargs={"novel_slug": "no-such-novel", "source_slug": "no-such-source"},
        )
        query = urlencode(pairs)
        return self.client.get(f"{url}?{query}" if query else url)

    def _check(self, route: str, cases: list[tuple[Pairs, Outcome]]) -> None:
        for pairs, expected in cases:
            with self.subTest(route=route, pairs=pairs):
                with _captured_params() as captured:
                    response = self._get(route, pairs)
                if expected[0] == "valid":
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(_received(route, captured), expected[1])
                    continue
                _, status, content_type, body = expected
                self.assertEqual(
                    (
                        response.status_code,
                        response["Content-Type"],
                        response.content.decode("utf-8"),
                    ),
                    (status, content_type, body),
                )

    def test_every_chapter_case_has_its_pinned_outcome(self) -> None:
        self._check("api:novel_chapters_by_source", CHAPTER_CASES)

    def test_every_source_detail_case_has_its_pinned_outcome(self) -> None:
        self._check("api:source_detail", SOURCE_DETAIL_CASES)

    def test_every_epub_case_has_its_pinned_outcome(self) -> None:
        self._check("api:download_source_epub", EPUB_CASES)

    def test_an_invalid_volume_is_400_before_the_novel_lookup(self) -> None:
        response = self._get("api:download_source_epub", [("volume", "abc")])
        self.assertEqual(response.status_code, 400)
