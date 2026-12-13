"""`verify` on the dev library: ten sources, 5 template and 5 custom.

The run is offline, on the records of 10 sources (5 template, 5 custom).
The dev library holds 32 crawled novels from 22 sources; four of those sources are
template-based (they import `lncrawl.templates`) and the rest are custom, so the fifth
template source, `novelfull.com` (`NovelFullCrawler`), is a constructed record: the dev
library's own capture of it kept its `meta.json` but no bodies (it sits in `.prune_trash`),
and a record without bodies cannot say anything about the body checks.

Offline records are v3-only, and every record the dev library
currently holds is a v2 `meta.json`: a run on one is refused cleanly (the `record` check
fails with the clear error, everything else `n/a`) instead of being mapped. The dev
library files are deliberately not regenerated here — a re-crawl writes v3 records, and
until then the body findings this library once held (a leaked translator line in
`chireads.com`, gaps in `truyenhoan.com`) are pinned on constructed records in
`test_verify` instead. The one record this test owns, `novelfull.com`'s, is v3 and is
still checked in full below.

The bodies are read from the real folders under `LNCRAWL_OUTPUT_PATH`, so the test skips on a
checkout with an empty library.
"""

import json
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.verify import Scorecard, verify_offline
from lncrawler_api.verify.checks import CHECK_NAMES, FAIL, NA, Check
from lncrawler_api.verify.sources import build_crawler_class

ensure_crawler_on_path()
from lncrawl.core.record import RECORD_VERSION

# (source name, family, path under the library, declared language of the record)
# The two custom replacements for the disabled `www.fanfiktion.de` / `ln.hako.vn`
# (their crawlers were deleted into `sources/disabled.yaml`, so they cannot be
# resolved any more): `www.webfic.com` (custom `Webfic`, 24 loose bodies, en) and
# `www.skynovels.net` (custom `SkyNovelsCrawler`, 2335 chapters streamed from its
# json.7z, es) — both enabled, both with every body present in the dev library and a
# passing language check on their samples (verified against the live library).
LIBRARY_SOURCES = (
    ("cyrisia.com", "template", "a contract marriage with the maid/cyrisia.com", "en"),
    ("freewebnovel.com", "template", "earth's greatest magus/freewebnovel.com", "en"),
    ("ranobehub.org", "template", "магия напрокат/ranobehub.org", "ru"),
    ("wuxiaworld.site", "template", "lord of mysteries/wuxiaworld.site", "en"),
    ("www.webfic.com", "custom", "wrong ride, right lover/www.webfic.com", "en"),
    ("ixdzs8.tw", "custom", "爺爺,我是重生,真不是鬼上身/ixdzs8.tw", "zh"),
    (
        "chireads.com",
        "custom",
        "je suis nul en intrigues politiques !/chireads.com",
        "fr",
    ),
    (
        "truyenhoan.com",
        "custom",
        "tram tuoi tu tien tu thuc tinh thien linh can bat đau/truyenhoan.com",
        "vi",
    ),
    ("www.skynovels.net", "custom", "maestro daoista gu/www.skynovels.net", "es"),
)

BODIES = [
    "The lamp room smelled of hot brass and salt. " * 60,
    "Mira unlocked the shop at four and the ovens were already warm. " * 55,
    "The map said the ridge ran north for another mile before it turned. " * 58,
]


def record_path(relative: str) -> Path:
    return Path(settings.LNCRAWL_OUTPUT_PATH) / relative / "meta.json"


def only(scorecard: Scorecard, name: str) -> Check:
    for item in scorecard.checks:
        if item.name == name:
            return item
    raise AssertionError(
        f"{name} is not in the scorecard: {[c.name for c in scorecard.checks]}"
    )


class DevLibraryTests(SimpleTestCase):
    """Nine crawled sources, verified offline, one per source folder of the dev library."""

    def setUp(self) -> None:
        missing = [
            name
            for name, _, path, _ in LIBRARY_SOURCES
            if not record_path(path).is_file()
        ]
        if missing:
            self.skipTest(f"not in the dev library: {missing}")

    def test_the_named_sources_are_the_families_they_claim(self) -> None:
        # The template/custom split is the source file's own, not a claim of this table.
        for name, family, _, _ in LIBRARY_SOURCES:
            with self.subTest(source=name):
                cls = build_crawler_class(name)
                self.assertIsNotNone(cls, f"no crawler registered for {name}")
                source = Path(cls.file_path).read_text(encoding="utf-8")
                is_template = "lncrawl.templates" in source
                self.assertEqual(is_template, family == "template", cls.file_path)

    def test_every_named_source_is_refused_as_a_v2_record(self) -> None:
        # Every named dev-library record is still a v2 meta.json, and
        # offline verification no longer maps one — it refuses it cleanly. Asserted per
        # source: all checks reported, `record` failing with the clear error, the rest
        # n/a, no body read. (Choice recorded in the module docstring: the dev library
        # files are not regenerated to v3 by this test.)
        read = 0
        for name, family, relative, language in LIBRARY_SOURCES:
            with self.subTest(source=name, family=family):
                scorecard = verify_offline(str(record_path(relative)))
                read += 1
                self.assertEqual(scorecard.source, name)
                self.assertEqual(
                    [item.name for item in scorecard.checks], list(CHECK_NAMES)
                )
                record_check = only(scorecard, "record")
                self.assertEqual(record_check.verdict, FAIL)
                self.assertIn("record_version None", record_check.detail)
                self.assertIn("no longer supported", record_check.detail)
                others = [item for item in scorecard.checks if item.name != "record"]
                self.assertTrue(
                    all(item.verdict == NA for item in others),
                    {item.name: item.verdict for item in scorecard.checks},
                )
                self.assertEqual(scorecard.chapters, 0)
                self.assertEqual(scorecard.bodies_read, 0)
                self.assertIsNone(scorecard.language)
                self.assertFalse(scorecard.passes)
                self.assertEqual([item.name for item in scorecard.failures], ["record"])
        self.assertEqual(read, len(LIBRARY_SOURCES))

    def test_a_v3_record_in_the_library_would_be_checked_in_full(self) -> None:
        # The guard on the test above: it must not keep passing by refusing records that
        # have actually been re-crawled to v3. If a named record stops being v2, this
        # fails and the refusal test above should be narrowed to the sources that remain.
        for name, family, relative, language in LIBRARY_SOURCES:
            with self.subTest(source=name):
                meta = json.loads(record_path(relative).read_text(encoding="utf-8"))
                self.assertNotEqual(
                    meta.get("record_version"),
                    RECORD_VERSION,
                    f"{name} is now a v3 record: update DevLibraryTests to check it in full",
                )


class ConstructedTemplateSourceTests(SimpleTestCase):
    """The fifth template source: `novelfull.com`, a record this test owns (see the docstring)."""

    def record(self) -> dict[str, object]:
        return {
            "record_version": RECORD_VERSION,
            "novel": {
                "title": "The Storm Engine",
                "url": "https://novelfull.com/novel/the-storm-engine.html",
                "source_key": "novelfull.com",
                "language": "en",
                "authors": ["A. Writer"],
                "genres": ["Fantasy"],
                "groups": ["The Team"],
                "work_type": "web_novel",
            },
            "volumes": [
                {
                    "id": 1,
                    "number": "1",
                    "title": "Volume 1",
                    "cover_url": "https://novelfull.com/cover/the-storm-engine.jpg",
                }
            ],
            "chapters": [
                {
                    "key": f"/novel/the-storm-engine/{index}.html",
                    "url": f"https://novelfull.com/novel/the-storm-engine/{index}.html",
                    "title": f"Chapter {index}",
                    "number": str(index),
                    "number_source": "site",
                    "kind": "main",
                    "volume": 1,
                }
                for index in (1, 2, 3)
            ],
            "crawl": {"completed": True},
        }

    def test_the_source_is_the_template_family_it_is_named_for(self) -> None:
        cls = build_crawler_class("novelfull.com")
        self.assertIsNotNone(cls)
        self.assertIn(
            "lncrawl.templates", Path(cls.file_path).read_text(encoding="utf-8")
        )

    def test_its_record_passes_every_check_it_can_answer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "the storm engine" / "novelfull.com"
            (folder / "json").mkdir(parents=True)
            (folder / "meta.json").write_text(
                json.dumps(self.record()), encoding="utf-8"
            )
            for index, body in enumerate(BODIES, start=1):
                (folder / "json" / f"{index:05d}.json").write_text(
                    json.dumps({"body": body}), encoding="utf-8"
                )
            scorecard = verify_offline(str(folder / "meta.json"))
        self.assertEqual([item.name for item in scorecard.checks], list(CHECK_NAMES))
        self.assertEqual(
            scorecard.failures, [], [item.detail for item in scorecard.failures]
        )
        self.assertEqual(scorecard.bodies_read, 3)
        self.assertEqual(
            {
                item.name: item.verdict
                for item in scorecard.checks
                if item.verdict == NA
            },
            {"search": NA, "browse": NA, "cover": NA, "locked": NA},
        )
