"""The shared status parser and the `_STATUSES` sweep.

62 sources used to carry their own status dict. 28 of them only translated words the whole
catalogue shares and now call `lncrawl.core.statuses.parse_status`; 34 keep a local map,
because their word means something else or is in their own language. The lint below is what
keeps the split honest: a local map may only hold a word the shared table cannot know, and
where it overlaps the table it must agree with it — otherwise moving the last key over would
silently change the source's status.
"""

import ast
from pathlib import Path
from typing import Any, ClassVar

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.constants import SOURCES_DIR
from lncrawl.core.statuses import COMMON_STATUSES, parse_status
from lncrawl.models import NovelStatus


def _value(node: ast.AST) -> Any:
    """The value of a status-map entry: a `NovelStatus` member's name or a constant."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Constant):
        return node.value
    raise ValueError(f"not a status map entry: {ast.dump(node)[:80]}")


def local_status_maps() -> dict[str, dict[Any, Any]]:
    """``{source file: {key: status name}}`` for every remaining local `_STATUSES` map."""
    maps: dict[str, dict[Any, Any]] = {}
    for path in sorted(Path(SOURCES_DIR).rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "_STATUSES" not in source:
            continue
        for node in ast.parse(source).body:
            if not isinstance(node, ast.Assign):
                continue
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "_STATUSES" not in names:
                continue
            if not isinstance(node.value, ast.Dict):
                continue
            maps[str(path.relative_to(SOURCES_DIR))] = {
                _value(key): _value(value)
                for key, value in zip(node.value.keys, node.value.values)
                if key is not None and value is not None
            }
    return maps


class ParseStatusTests(SimpleTestCase):
    def test_the_shared_words_mean_what_the_sources_meant(self) -> None:
        for word, status in (
            ("ongoing", NovelStatus.ongoing),
            ("on going", NovelStatus.ongoing),
            ("releasing", NovelStatus.ongoing),
            ("translating", NovelStatus.ongoing),
            ("in_progress", NovelStatus.ongoing),
            ("completed", NovelStatus.completed),
            ("complete", NovelStatus.completed),
            ("finished", NovelStatus.completed),
            ("hiatus", NovelStatus.hiatus),
            ("on hold", NovelStatus.hiatus),
            ("paused", NovelStatus.hiatus),
            ("inactive", NovelStatus.hiatus),
            ("stub", NovelStatus.unknown),
        ):
            with self.subTest(word=word):
                self.assertIs(parse_status(word), status)

    def test_a_capitalised_word_is_read_too(self) -> None:
        # Keys are case-insensitive; readnovel_eu's map was uppercase.
        self.assertIs(parse_status("Ongoing"), NovelStatus.ongoing)
        self.assertIs(parse_status("HIATUS"), NovelStatus.hiatus)

    def test_a_word_the_table_does_not_know_is_none(self) -> None:
        self.assertIsNone(parse_status("dropped"))
        self.assertIsNone(parse_status("cancelled"))
        self.assertIsNone(parse_status("canceled"))
        self.assertIsNone(parse_status("連載中"))
        self.assertIsNone(parse_status("tamamlandı"))
        self.assertIsNone(parse_status(""))
        self.assertIsNone(parse_status(None))

    def test_whitespace_is_the_callers_business(self) -> None:
        # The 28 converted call sites keep the `.strip()`/`.lower()` they had, so a padded
        # word reads exactly as it did before the sweep (usually: not at all).
        self.assertIsNone(parse_status(" ongoing"))
        self.assertIs(parse_status(" ongoing ".strip()), NovelStatus.ongoing)


class LocalStatusMapTests(SimpleTestCase):
    """A local `_STATUSES` exists only for a word the shared table cannot decide."""

    maps: ClassVar[dict[str, dict[Any, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.maps = local_status_maps()

    def test_a_local_map_keeps_at_least_one_unshared_word(self) -> None:
        only_shared = sorted(
            path
            for path, mapping in self.maps.items()
            if all(key in COMMON_STATUSES for key in mapping)
        )
        self.assertEqual(
            only_shared,
            [],
            "these maps hold nothing `lncrawl.core.statuses.parse_status` cannot decide: "
            "convert them to the shared parser",
        )

    def test_a_local_map_agrees_with_the_shared_table(self) -> None:
        # If a local map read a shared word differently, moving that key over would change
        # the source's status: the reason `dropped`/`cancelled` are NOT shared keys.
        disagreements = [
            (path, key, value)
            for path, mapping in self.maps.items()
            for key, value in mapping.items()
            if key in COMMON_STATUSES and COMMON_STATUSES[key].name != value
        ]
        self.assertEqual(disagreements, [])
