"""The MTL disclosure regex, merged into one, and the per-site rules around it.

 The merged regex lives in `lncrawl/core/mtl_flags.py`; the three copies import it and narrows `truyenyy`'s "convert" rule to the site's own credit line.

Two objects live there, and this module keeps them apart:

- `DISCLOSURE_RE` is the regex, the widest of the three copies, and it answers a **novel-level**
  question — the purge deletes a novel on `translation_type = 'mtl'`, which this regex is allowed to
  set. The three sources, the WordPress template and the v2 adapter use it.
- `FLAG_DISCLOSURE_RE` is the **flag** set: the same regex plus the guarded bare acronym
  and the other catalogue languages. Only `chapter_flags` reads it; a mention is evidence, not a
  verdict.

The `drunkentls` capture next to this test is the site's real text, taken before the merge. It
records what the old `wpcom_html` copy, the old `drunkentls` copy, the regex and the flag set
each say: the copies agree on all 13 rows, so the merge changed **nothing** on real text
(`changed: 0`), and exactly one row is evidence for the flag set alone.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any, ClassVar

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import CRAWLER_DIR, ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core.mtl_flags import DISCLOSURE_RE, FLAG_DISCLOSURE_RE
from lncrawl.templates import wpcom_html

DATA = Path(__file__).with_name("data")
SOURCES = Path(CRAWLER_DIR) / "sources"


def load_source(relative: str) -> Any:
    """Load a source module by path, the way the registry does."""
    path = SOURCES / relative
    spec = importlib.util.spec_from_file_location("test_source_" + path.stem, path)
    assert spec is not None
    loader = spec.loader
    assert loader is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class MergedDisclosureTests(SimpleTestCase):
    def test_the_three_copies_are_the_shared_regex(self) -> None:
        for relative in ("en/d/drunkentls.py", "en/w/woctranslations.py"):
            with self.subTest(source=relative):
                module = load_source(relative)
                self.assertIs(module._MTL_DISCLOSURE_RE, DISCLOSURE_RE)
                # A source reads a novel-level verdict, never the step-3 flag set.
                self.assertIsNot(module._MTL_DISCLOSURE_RE, FLAG_DISCLOSURE_RE)
        self.assertIs(wpcom_html._MTL_DISCLOSURE_RE, DISCLOSURE_RE)

    def test_the_narrow_regex_is_the_widest_old_copy(self) -> None:
        # The wpcom_html copy is the widest; it knew "will be", the drunkentls copy did not.
        for text in (
            "This will be an MTL after chapter 100.",
            "It is an edited MTL.",
            "This is a high-quality MTL.",
        ):
            with self.subTest(text=text):
                self.assertTrue(DISCLOSURE_RE.search(text))

    def test_the_flag_set_widens_it_where_the_old_copies_differed(self) -> None:
        # The bare acronym and the other catalogue languages are evidence too,
        # and they never reach a source's own verdict.
        for text in (
            "MTL version, unedited.",
            "read the MTL on Wuxiaworld",
            "机翻, please excuse the quality.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(DISCLOSURE_RE.search(text))
                self.assertIsNotNone(FLAG_DISCLOSURE_RE.search(text))

    def test_the_guards_of_the_old_copies_survive(self) -> None:
        for text in ("Better than MTL.", "No MTL here.", "This is not an MTL."):
            with self.subTest(text=text):
                self.assertFalse(DISCLOSURE_RE.search(text))
                self.assertFalse(FLAG_DISCLOSURE_RE.search(text))

    def test_the_drunkentls_capture(self) -> None:
        payload = json.loads(
            (DATA / "drunkentls_disclosure.json").read_text(encoding="utf-8")
        )
        rows = payload["rows"]
        self.assertEqual(len(rows), 13)
        for row in rows:
            with self.subTest(post=row["post"], text=row["text"][:60]):
                where = f"the recorded capture disagrees on post {row['post']}"
                disclosure = bool(DISCLOSURE_RE.search(row["text"]))
                self.assertEqual(disclosure, row["disclosure_match"], where)
                flagged = bool(FLAG_DISCLOSURE_RE.search(row["text"]))
                self.assertEqual(flagged, row["flag_match"], where)
                # The two old copies agree with each other and with the regex on every row.
                self.assertEqual(row["wpcom_match"], row["drunkentls_match"], where)
                self.assertEqual(
                    row["drunkentls_match"], row["disclosure_match"], where
                )
        # The merge changed nothing on real text: that is what the capture records.
        self.assertEqual(payload["changed"], 0)
        self.assertEqual(payload["disagreements"], [])
        # One row is evidence the verdict regex deliberately does not use.
        flag_only = [
            row for row in rows if row["flag_match"] and not row["disclosure_match"]
        ]
        self.assertEqual(len(flag_only), payload["flag_only"])
        self.assertEqual(len(flag_only), 1)
        self.assertIn("unedited MTL", flag_only[0]["text"])
        # Before the split, one regex answered like the flag set: that was the defect.
        self.assertTrue(
            all(row["merged_before_fix"] == row["flag_match"] for row in rows)
        )


class TruyenyyCreditTests(SimpleTestCase):
    """The converter rule is the site's credit line, not the word in prose."""

    module: ClassVar[Any]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.module = load_source("vi/t/truyenyy.py")

    def test_a_credit_line_is_a_disclosure(self) -> None:
        block = "Tác giả: Ai Đó\nThể loại: Tiên Hiệp\nConvert: Một Người\nVăn án\nTruyện kể về..."
        for line in ("Convert: Bob", "Converter: Bob", "CV: Bob", "  convert : Bob"):
            with self.subTest(line=line):
                self.assertIsNotNone(self.module._CONVERT_CREDIT_RE.search(line))
        self.assertIsNotNone(self.module._CONVERT_CREDIT_RE.search(block))

    def test_ordinary_prose_is_not_a_disclosure(self) -> None:
        for text in (
            "Nửa sau là convert, mong bạn thông cảm.",  # the note the old rule also caught
            "The converter did a good job on this chapter.",
            "You can convert the file with any tool.",
            "Văn án\nConvert là một truyện hay.",  # the word inside the synopsis, not a label
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.module._CONVERT_CREDIT_RE.search(text))
