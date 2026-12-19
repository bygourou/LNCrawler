"""The source query parsers (``services/novels``): every case's outcome, pinned literally.

Each case is a query string with its outcome. Valid input gives the parsed value. Invalid input gives
our ``ValidationError`` rendered by ``ninja_api.on_exception``, the handler the router's errors go
through: the status, the Content-Type and the exact body bytes. The outcomes were captured from the DRF
query serializers that the parsers replaced, and each one is pinned here.
"""

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from django.http import HttpResponse, QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from api_project.ninja_api import ninja_api
from lncrawler_api import api_errors
from lncrawler_api.models import NovelFromSource
from lncrawler_api.services.novels import (
    parse_chapters_by_source_params,
    parse_source_detail_languages,
    parse_source_epub_volume,
)
from lncrawler_api.tests.helpers import make_novel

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


def _query(pairs: Pairs) -> QueryDict:
    return QueryDict(urlencode(pairs))


def _render(exc: Exception) -> HttpResponse:
    return ninja_api.on_exception(RequestFactory().get("/"), exc)


def _pinned(cases: list[tuple[Pairs, Outcome]], pairs: Pairs) -> Outcome:
    """The pinned outcome of ``pairs`` in a case table."""
    for case_pairs, outcome in cases:
        if case_pairs == pairs:
            return outcome
    raise KeyError(pairs)


def _outcome(
    parse: Callable[[QueryDict], Any], pairs: Pairs, chapters: bool
) -> Outcome:
    """The outcome of one query string, in the shape the case tables pin."""
    try:
        parsed = parse(_query(pairs))
    except api_errors.ValidationError as exc:
        response = _render(exc)
        return (
            "invalid",
            response.status_code,
            response["Content-Type"],
            response.content.decode("utf-8"),
        )
    if chapters:
        return ("valid", [parsed.search, parsed.around])
    return ("valid", parsed)


class ChapterQueryTests(SimpleTestCase):
    def test_every_case_has_its_pinned_outcome(self) -> None:
        for pairs, expected in CHAPTER_CASES:
            with self.subTest(pairs=pairs):
                self.assertEqual(
                    _outcome(parse_chapters_by_source_params, pairs, chapters=True),
                    expected,
                )

    def test_invalid_around_pins_the_body(self) -> None:
        with self.assertRaises(api_errors.ValidationError) as caught:
            parse_chapters_by_source_params(_query([("around", "zz")]))
        response = _render(caught.exception)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content),
            {
                "detail": "A valid integer is required.",
                "code": "invalid",
                "errors": {"around": ["A valid integer is required."]},
            },
        )

    def test_errors_keep_the_field_order_of_the_serializer(self) -> None:
        with self.assertRaises(api_errors.ValidationError) as caught:
            parse_chapters_by_source_params(
                _query([("around", "0"), ("search", "a\x00")])
            )
        body = caught.exception.error_body()
        self.assertEqual(list(body.get("errors", {})), ["search", "around"])

    def test_too_large_around_pins_the_bound_message(self) -> None:
        with self.assertRaises(api_errors.ValidationError) as caught:
            parse_chapters_by_source_params(_query([("around", "9223372036854775808")]))
        message = "Ensure this value is less than or equal to 9223372036854775807."
        self.assertEqual(
            json.loads(_render(caught.exception).content),
            {"detail": message, "code": "invalid", "errors": {"around": [message]}},
        )


class SourceDetailQueryTests(SimpleTestCase):
    def test_every_case_has_its_pinned_outcome(self) -> None:
        for pairs, expected in SOURCE_DETAIL_CASES:
            with self.subTest(pairs=pairs):
                self.assertEqual(
                    _outcome(parse_source_detail_languages, pairs, chapters=False),
                    expected,
                )


class EpubQueryTests(SimpleTestCase):
    def test_every_case_has_its_pinned_outcome(self) -> None:
        for pairs, expected in EPUB_CASES:
            with self.subTest(pairs=pairs):
                self.assertEqual(
                    _outcome(parse_source_epub_volume, pairs, chapters=False),
                    expected,
                )


class SourceQueryEndpointTests(TestCase):
    """The three routes answer an invalid query with the body pinned in the case tables."""

    def setUp(self) -> None:
        self.novel = make_novel("Query Errors", "query-errors")
        self.source = NovelFromSource.objects.get(novel=self.novel)
        self.source.source_slug = "query-src"
        self.source.save(update_fields=["source_slug"])

    def _assert_pinned(
        self, response: Any, pairs: Pairs, cases: list[tuple[Pairs, Outcome]]
    ) -> None:
        # Byte for byte: the client contract includes the key order of the error body.
        expected = _pinned(cases, pairs)
        self.assertEqual(
            (
                "invalid",
                response.status_code,
                response["Content-Type"],
                response.content.decode("utf-8"),
            ),
            expected,
        )

    def test_source_detail_rejects_an_unsupported_language(self) -> None:
        url = reverse(
            "api:source_detail",
            kwargs={
                "novel_slug": self.novel.slug,
                "source_slug": self.source.source_slug,
            },
        )
        response = self.client.get(url, {"languages": "zz"})
        self._assert_pinned(response, [("languages", "zz")], SOURCE_DETAIL_CASES)

    def test_chapters_by_source_rejects_a_bad_around(self) -> None:
        url = reverse(
            "api:novel_chapters_by_source",
            kwargs={
                "novel_slug": self.novel.slug,
                "source_slug": self.source.source_slug,
            },
        )
        response = self.client.get(url, {"around": "0"})
        self._assert_pinned(response, [("around", "0")], CHAPTER_CASES)

    def test_epub_rejects_a_bad_volume(self) -> None:
        url = reverse(
            "api:download_source_epub",
            kwargs={
                "novel_slug": self.novel.slug,
                "source_slug": self.source.source_slug,
            },
        )
        response = self.client.get(url, {"volume": "abc"})
        self._assert_pinned(response, [("volume", "abc")], EPUB_CASES)
