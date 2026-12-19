"""Shared fixtures and helpers for the lncrawler_api test suite."""

import json
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple, cast

from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from ninja.responses import NinjaJSONEncoder

from lncrawler_api.models import Chapter, ExternalSource, Novel, NovelFromSource
from lncrawler_api.models.sources_models import refresh_novel_adult
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.services.novel_naming import refresh_naming


def shape(value: Any) -> Any:
    """The key order and leaf types of a payload, as nested tuples.

    An object is a tuple of ``(key, shape)`` pairs in key order, an array a tuple of the distinct
    shapes of its items, and a leaf its Python type name. Snapshot tests pin these literally.
    """
    if isinstance(value, Mapping):
        return tuple((key, shape(item)) for key, item in value.items())
    if isinstance(value, list):
        distinct: list[Any] = []
        for item in value:
            item_shape = shape(item)
            if item_shape not in distinct:
                distinct.append(item_shape)
        return tuple(distinct)
    return type(value).__name__


class Nullable(NamedTuple):
    """A container snapshot that also accepts None. Leaves say so with a ``?`` suffix instead."""

    shape: Any


def nullable(shape: Any) -> Nullable:
    """Mark a container snapshot (object or array) as one that may be None."""
    return Nullable(shape)


def matches_shape(value: Any, expected: Any) -> bool:
    """Whether ``value`` has the key order, leaf types and nulls of ``expected`` (a snapshot).

    An object is a tuple of ``(key, shape)`` pairs: its key set and order must match. An array is a
    tuple holding the shape of its items: each item must match it, and ``()`` accepts only an empty
    array. A leaf is a type name (``"str"``), several names joined by ``|`` (``"float|int"``), or
    ``"NoneType"`` for a value that is always None. None is accepted only where the snapshot says so:
    a leaf with a ``?`` suffix (``"str?"``) or an object/array wrapped in ``nullable(...)``.
    """
    if isinstance(expected, Nullable):
        return value is None or matches_shape(value, expected.shape)
    if value is None:
        return expected == "NoneType" or (
            isinstance(expected, str) and expected.endswith("?")
        )
    if isinstance(value, Mapping):
        if not isinstance(expected, tuple):
            return False
        keys = tuple(key for key, _ in expected)
        if tuple(value) != keys:
            return False
        return all(matches_shape(value[key], child) for key, child in expected)
    if isinstance(value, list):
        if not isinstance(expected, tuple):
            return False
        if not expected:
            return not value
        return all(
            any(matches_shape(item, alternative) for alternative in expected)
            for item in value
        )
    if not isinstance(expected, str):
        return False
    return type(value).__name__ in expected.removesuffix("?").split("|")


Scenario = tuple[str, str, Callable[[], Any]]
"""A ``(label, snapshot key, build)`` triple: ``build()`` returns one payload output."""


class Measured(NamedTuple):
    """One scenario's output, its snapshot key and its query count."""

    label: str
    key: str
    output: Any
    queries: int


def measure(scenarios: Iterable[Scenario]) -> list[Measured]:
    """Run each scenario against a cold cache and count the queries its build runs."""
    results: list[Measured] = []
    for label, key, build in scenarios:
        cache.clear()
        with CaptureQueriesContext(connection) as captured:
            output = build()
        results.append(Measured(label, key, output, len(captured.captured_queries)))
    return results


def assert_snapshot(
    test: TestCase,
    measured: Measured,
    shapes: Mapping[str, Any],
    queries: Mapping[str, int],
    items: Mapping[str, int],
) -> None:
    """Assert a scenario has its snapshot's shape, its pinned query count and, for a list, its length.

    A ``many:<key>`` scenario is a list: it must hold ``items[label]`` objects, each matching the
    ``<key>`` snapshot.
    """
    if measured.key.startswith("many:"):
        expected = shapes[measured.key.removeprefix("many:")]
        test.assertIsInstance(measured.output, list, measured.label)
        test.assertEqual(len(measured.output), items[measured.label], measured.label)
        ok = all(matches_shape(item, expected) for item in measured.output)
    else:
        ok = matches_shape(measured.output, shapes[measured.key])
    test.assertTrue(ok, f"{measured.label}: {shape(measured.output)}")
    test.assertEqual(measured.queries, queries[measured.label], measured.label)


def drop_leaked_prewindow_index() -> None:
    """Undo the one thing a migration round trip past 0130 cannot: its leaked index.

    The window migration (0137) attaches ``chapter_pos_idx`` as the deferrable
    ``chapter_pos_uniq`` constraint, and Postgres renames an index when a constraint
    takes it over, so reversing 0130 finds no ``chapter_pos_idx`` to drop (and
    reversing 0137 is a noop). Re-applying 0130 then builds a second,
    *non*-deferrable unique index on the same columns, which would refuse the
    plain renumbering the deferrable constraint exists to allow — and on a reused
    ``--keepdb`` database that duplicate breaks later tests. Prod never takes
    this path — the rollback keeps the pre-window migration applied and reverses
    only the window — so callers remove the duplicate to leave the schema a
    plain forward pass would leave.
    """
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
            "WHERE c.relname = 'chapter_pos_idx' "
            "AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = c.oid)"
        )
        if cur.fetchone():
            cur.execute("DROP INDEX chapter_pos_idx")


def write_chapter(source_dir: str, number: int, body_size: int = 3000) -> str:
    """Write a chapter JSON file big enough to count as real content."""
    json_dir = os.path.join(source_dir, "json")
    os.makedirs(json_dir, exist_ok=True)
    path = os.path.join(json_dir, f"{number:05}.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            {"title": f"Chapter {number}", "body": "word " * (body_size // 5)},
            handle,
        )
    return path


def make_novel(
    title: str, slug: str, novel_path: str | None = None, **source_fields: Any
) -> Novel:
    """A novel with one English source titled ``title``; that source names the novel.

    ``source_fields`` set other fields of that source (language, votes, ...). The novel's
    path defaults to its slug. Tests that count their own sources, or that need the adult or
    language majority to come from their own sources, use ``bare_novel`` instead.
    """
    novel = bare_novel(slug, novel_path)
    make_source(novel, title=title, **source_fields)
    return novel


def bare_novel(slug: str, novel_path: str | None = None) -> Novel:
    """A novel with no sources yet: the first ``make_source`` call names it."""
    return Novel.objects.create(slug=slug, novel_path=novel_path or slug)


def make_source(
    novel: Novel,
    language: str = "en",
    external: ExternalSource | None = None,
    **fields: Any,
) -> NovelFromSource:
    """An English (or ``language``) source of ``novel``, on ``external`` or else on its own external site.

    ``fields`` override the defaults (title, source_url) and set any other source field. The
    novel's canonical source is refreshed afterwards, as the write paths do.
    """
    # Unique per call: a novel may get several sources from this helper, and tests create their own
    # ExternalSource rows with hand-picked names, so the defaults must never repeat.
    tag = uuid.uuid4().hex[:8]
    if external is None:
        external = ExternalSource.objects.create(source_name=f"src-{novel.slug}-{tag}")
    values = {
        "title": str(novel),
        "source_url": f"http://{novel.slug}-{tag}/1",
        **fields,
    }
    source = NovelFromSource.objects.create(
        novel=novel, external_source=external, language=language, **values
    )
    refresh_naming(novel)
    return source


def set_adult(source: NovelFromSource, value: bool = True) -> None:
    """Save the adult flag of ``source`` and re-derive its novel, as the write paths do."""
    source.is_adult = value
    source.save(update_fields=["is_adult"])
    refresh_novel_adult([source.novel_id])


class MergeTestCase(TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="lncrawl-merge-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.output = override_settings(LNCRAWL_OUTPUT_PATH=self.tmp)
        self.output.enable()
        self.addCleanup(self.output.disable)

    def make_source(
        self,
        novel: Novel,
        external_source: ExternalSource,
        title: str,
        url: str,
        novel_folder: str,
        source_folder: str,
        chapters: int = 0,
    ) -> NovelFromSource:
        abs_dir = os.path.join(self.tmp, novel_folder, source_folder)
        os.makedirs(abs_dir, exist_ok=True)
        for number in range(1, chapters + 1):
            write_chapter(abs_dir, number)
        if novel.novel_path != novel_folder:
            novel.novel_path = novel_folder
            novel.save(update_fields=["novel_path"])
        source = NovelFromSource.objects.create(
            novel=novel,
            external_source=external_source,
            title=title,
            source_url=url,
            source_folder=source_folder,
            source_slug=source_folder,
            language="en",
            status="Ongoing",
            synopsis="",
        )
        for number in range(1, chapters + 1):
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=number,
                url=f"{url}/ch{number}",
                title=f"Chapter {number}",
            )
        # Reload: the stored stats were written after the instance was created.
        refresh_chapter_stats([source.pk])
        source.refresh_from_db()
        # The refresh dropped the FK caches create() set; restore them from
        # the objects just saved, so reading paths/str on the returned source
        # does not re-query its novel and external source.
        source.novel = novel
        source.external_source = external_source
        refresh_naming(novel)
        return source


class LanguageAwareSourceTestCase(TestCase):
    """Shared fixtures: one novel with an English and a French source."""

    def setUp(self) -> None:
        cache.clear()
        self.novel = Novel.objects.create(slug="bilingue", novel_path="b")
        self.en_source = make_source(
            self.novel,
            external=ExternalSource.objects.create(source_name="en-site"),
            title="English",
            source_url="http://en/1",
            language="en",
            upvotes=0,
            downvotes=5,
        )
        self.fr_source = make_source(
            self.novel,
            external=ExternalSource.objects.create(source_name="fr-site"),
            title="Français",
            source_url="http://fr/1",
            language="fr",
            upvotes=3,
            downvotes=0,
        )

    def _novel_slugs(self, response: Any) -> list[str]:
        return [n["slug"] for n in payload(response)["top_novels"]]


def payload(response: object) -> Any:
    """The parsed JSON body of a test client response, or None when it has no content.

    Django's stubs type a test client response as ``_MonkeyPatchedWSGIResponse``, which has no
    ``json`` method known to the type checker; one cast here beats a suppression at each call site.
    """
    if not getattr(cast(Any, response), "content", b""):
        return None
    return cast(Any, response).json()


_ISO_DATETIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$"
)


def _normalize_iso_datetime(value: str) -> str:
    match = _ISO_DATETIME_RE.match(value)
    if match is None:
        return value
    date, time, fraction, tz = match.groups()
    milliseconds = ((fraction or "") + "000")[:3]
    normalized_tz = "+00:00" if tz == "Z" else (tz or "")
    return f"{date}T{time}.{milliseconds}{normalized_tz}"


def normalize_json_datetimes(value: Any) -> Any:
    """Truncate ISO datetimes in a parsed JSON payload to millisecond precision.

    The payload strings from ``_repr.datetime_iso`` keep microseconds, while the HTTP response
    goes through Ninja's encoder, which emits milliseconds. Both sides of a comparison are truncated
    the same way, so the contract tests match what a client receives. The cost: a microsecond drift
    in a payload string is not caught here; ``ReprHelperTests`` pins the microsecond value.
    """
    if isinstance(value, dict):
        return {key: normalize_json_datetimes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_json_datetimes(item) for item in value]
    if isinstance(value, str):
        return _normalize_iso_datetime(value)
    return value


def api_json(data: Any) -> Any:
    """``data`` as a Ninja response body: Ninja's JSON encoder, then parsed back."""
    return json.loads(json.dumps(data, cls=NinjaJSONEncoder))


def assert_same_json(test_case: TestCase, actual: Any, expected: Any) -> None:
    """Assert two parsed JSON payloads match in values and in key order.

    The comparison recurses into every nested object and list, so a
    key reordering (or a dropped/added key) at any nesting level fails,
    with the JSON path of the first difference. ISO datetimes are
    normalized to millisecond precision on both sides first.
    """
    _assert_same_json(
        test_case,
        normalize_json_datetimes(actual),
        normalize_json_datetimes(expected),
        "$",
    )


def _assert_same_json(
    test_case: TestCase, actual: Any, expected: Any, path: str
) -> None:
    if isinstance(expected, dict):
        test_case.assertIsInstance(actual, dict, path)
        test_case.assertEqual(list(actual), list(expected), path)
        for key, expected_value in expected.items():
            _assert_same_json(test_case, actual[key], expected_value, f"{path}.{key}")
    elif isinstance(expected, list):
        test_case.assertIsInstance(actual, list, path)
        test_case.assertEqual(len(actual), len(expected), path)
        for index, (actual_item, expected_item) in enumerate(
            zip(actual, expected, strict=True)
        ):
            _assert_same_json(test_case, actual_item, expected_item, f"{path}[{index}]")
    else:
        test_case.assertEqual(actual, expected, path)
