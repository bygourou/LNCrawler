"""Chapter bodies named by key, and the reuse of what a previous crawl left.

A body is ``json/<sha1(key)[:16]>.json``, so a chapter the site inserts mid-list renames
nothing: the next crawl finds each chapter's body through the previous ``meta.json`` and
downloads only the chapters it does not have. The word count, the fingerprint and the norm
length are written in the same record entry while the body is in memory.

The crawls here are the real ``App.start_download`` pipeline over a fake source: the archive
test builds a real ``json.7z``, because "not extracted" is the child process's behaviour.
"""

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from django.test import SimpleTestCase

from lncrawler_api.services.record import Record, read_record
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import app as core_app
from lncrawl.core import downloader, novel_info
from lncrawl.core.app import App
from lncrawl.core.crawler import Crawler
from lncrawl.core.fingerprint import fingerprint
from lncrawl.core.keys import chapter_key
from lncrawl.models import Chapter
from lncrawl.utils.words import count_words

HAS_7Z = shutil.which("7z") is not None
SITE = "https://stub.invalid"
NOVEL_URL = SITE + "/novel"
# Enough words to be fingerprinted (the minimum is 200 tokens) and readable.
WORDS = 260


def url(number: int) -> str:
    return f"{NOVEL_URL}/chapter-{number}"


def body(marker: str) -> str:
    return f"<p>{marker} " + " ".join(["word"] * WORDS) + "</p>"


def chapter(number: int, url_: str | None = None) -> Chapter:
    """A TOC entry at ``number`` whose title follows its URL, as an unchanged title must."""
    url_ = url_ or url(number)
    return Chapter(id=number, url=url_, title=f"Chapter {url_.rsplit('-', 1)[-1]}")


def key_collisions(logs: Any) -> list[str]:
    """The downloader warnings saying a chapter shares its key with one before it."""
    return [line for line in logs.output if "share the key" in line]


class Site(Crawler):
    """A source whose bodies are the mapping it was handed; every fetch is recorded."""

    base_url = SITE + "/"
    source_name = "stub.invalid"
    language = "en"

    def __init__(
        self,
        bodies: Mapping[str, str | Callable[[Chapter], str | None]],
        calls: list[str],
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.bodies = bodies
        self.calls = calls

    def download_chapter_body(self, chapter: Chapter) -> str | None:  # type: ignore[override]  # ty: ignore[incompatible-method-override]  # a missing body is None here; the stub has no body to give
        self.calls.append(chapter.url)
        value = self.bodies.get(chapter.url)
        # A callable gives a source whose two entries share one URL different bodies.
        if callable(value):
            return value(chapter)  # ty: ignore[invalid-explicit-return]  # ty loses the callable signature here; mypy keeps it
        return value if isinstance(value, str) else None


class CrawlCase(SimpleTestCase):
    def setUp(self) -> None:
        tmp = tempfile.mkdtemp(prefix="lncrawl-bodies-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.tmp = Path(tmp)
        self.source_dir = self.tmp / "a-novel" / "stub.invalid"

    def make_app(
        self,
        chapters: list[Chapter],
        bodies: Mapping[str, str | Callable[[Chapter], str | None]],
        site: type[Site] = Site,
    ) -> tuple[App, list[str]]:
        """An app ready for ``start_download``, as ``get_novel_info`` leaves it."""
        calls: list[str] = []
        # One worker: the order the bodies were fetched in is part of what these tests read.
        crawler = site(bodies, calls, workers=1)
        crawler.novel_url = NOVEL_URL
        crawler.novel_title = "A Novel"
        crawler.chapters = chapters
        os.makedirs(self.source_dir, exist_ok=True)
        novel_info.format_novel(crawler)
        app = App()
        app.crawler = crawler
        app.output_path = str(self.source_dir)
        app.chapters = crawler.chapters[:]
        return app, calls

    def crawl(
        self,
        chapters: list[Chapter],
        bodies: Mapping[str, str | Callable[[Chapter], str | None]],
        site: type[Site] = Site,
    ) -> tuple[App, list[str]]:
        app, calls = self.make_app(chapters, bodies, site)
        app.start_download()
        return app, calls

    def crawl_capturing_early_record(
        self,
        chapters: list[Chapter],
        bodies: Mapping[str, str | Callable[[Chapter], str | None]],
    ) -> tuple[App, list[str], dict[str, Any]]:
        """A crawl that also keeps the record written before the bodies."""
        app, calls = self.make_app(chapters, bodies)
        early: list[dict[str, Any]] = []
        real = downloader.fetch_chapter_body

        def snapshot(app_: App, previous: Any = None) -> None:
            early.append(
                json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
            )
            return real(app_, previous)

        with mock.patch.object(core_app, "fetch_chapter_body", snapshot):
            app.start_download()
        self.assertEqual(
            len(early), 1, "the crawl must write the record before the bodies"
        )
        return app, calls, early[0]

    def record(self) -> Record:
        """The record on disk, validated the way the importer validates it."""
        data = json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(data["record_version"], 3)
        return read_record(data)

    def stored(self, body_file: str | None) -> dict[str, Any]:
        """The body stored under a name: the loose file, or the json.7z member."""
        assert (
            body_file is not None
        )  # narrowing for mypy; every caller names a stored body
        stored = downloader._read_stored_batch(self.source_dir, [(0, body_file)]).get(0)
        assert (
            stored is not None
        )  # narrowing for mypy; a missing body fails the test here
        return stored


class ResumedPositionalCrawlTests(CrawlCase):
    """A v2 crawl killed in its body phase: the record has the new positions, the files the old.

    ``u1`` and ``u2`` are stored at positions 1 and 2 while the record already lists
    ``u0,u1,u2`` at 1, 2, 3 (a chapter was inserted and the old code died before writing
    ``u0``). A v2 entry is matched by *position*, so without the stored-URL guard each chapter
    would take its neighbour's file and rewrite it under its own metadata.
    """

    def setUp(self) -> None:
        super().setUp()
        (self.source_dir / "json").mkdir(parents=True)
        entries = [
            {"id": 1, "url": url(0), "title": "Chapter 0"},
            {"id": 2, "url": url(1), "title": "Chapter 1"},
            {"id": 3, "url": url(2), "title": "Chapter 2"},
        ]
        meta = {"novel": {"title": "A Novel", "url": NOVEL_URL, "chapters": entries}}
        (self.source_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        for position, stored_at in ((1, 1), (2, 2)):
            (self.source_dir / "json" / f"{position:05}.json").write_text(
                json.dumps(
                    {
                        "id": position,
                        "url": url(stored_at),
                        "title": f"Chapter {stored_at}",
                        "body": f"<h1>Chapter {stored_at}</h1>{body(f'old{stored_at}')}",
                        "success": True,
                        "images": {},
                    }
                ),
                encoding="utf-8",
            )
        self.bodies = {url(n): body(f"new{n}") for n in (0, 1, 2)}

    def test_a_positional_match_never_reuses_another_chapters_file(self) -> None:
        app, calls = self.crawl(
            [chapter(1, url(0)), chapter(2, url(1)), chapter(3, url(2))], self.bodies
        )

        # Every chapter's stored URL disagrees with the record's position, so all are fetched.
        self.assertEqual(calls, [url(0), url(1), url(2)])
        for position, marker in ((1, "new0"), (2, "new1"), (3, "new2")):
            with self.subTest(position=position):
                stored = json.loads(
                    (self.source_dir / "json" / f"{position:05}.json").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertEqual(stored["url"], app.chapters[position - 1].url)
                self.assertIn(marker, stored["body"])
        self.assertEqual(
            [entry.body_file for entry in self.record().chapters],
            ["json/00001.json", "json/00002.json", "json/00003.json"],
        )


class AdoptedBodyReadTests(CrawlCase):
    """A position-named body adopted before the record exists is read once."""

    def legacy_folder(
        self, count: int = 3
    ) -> dict[str, str | Callable[[Chapter], str | None]]:
        """A folder with no record: each body sits at the position it was written under."""
        (self.source_dir / "json").mkdir(parents=True)
        for n in range(1, count + 1):
            (self.source_dir / "json" / f"{n:05}.json").write_text(
                json.dumps(
                    {
                        "id": n,
                        "url": url(n),
                        "title": f"Chapter {n}",
                        "body": f"<h1>Chapter {n}</h1>{body(f'legacy{n}')}",
                        "success": True,
                        "images": {},
                    }
                ),
                encoding="utf-8",
            )
        return {url(n): body(f"fresh{n}") for n in range(1, count + 1)}

    def test_an_adopted_body_is_read_once_per_chapter(self) -> None:
        bodies = self.legacy_folder()
        names = [f"json/{n:05}.json" for n in (1, 2, 3)]
        reads = []
        real = downloader._read_json_file

        def spy(path: Path) -> dict[str, Any] | None:
            reads.append(Path(path).relative_to(self.source_dir).as_posix())
            return real(path)

        with mock.patch.object(downloader, "_read_json_file", spy):
            # One read per chapter: the adoption probe's read is the one the body pass uses,
            # not a first of two (nothing is fetched here, so a second read would show up).
            app, calls = self.crawl([chapter(n) for n in (1, 2, 3)], bodies)

        self.assertEqual(calls, [])
        self.assertEqual(sorted(reads), names)
        self.assertEqual([app.chapters[n].body_file for n in (0, 1, 2)], names)

    def test_the_adopted_cache_is_emptied_as_the_bodies_are_consumed(self) -> None:
        bodies = self.legacy_folder()
        app, calls = self.make_app([chapter(n) for n in (1, 2, 3)], bodies)

        previous = downloader.prepare_chapter_bodies(app)
        self.assertEqual(sorted(previous.adopted), [1, 2, 3])

        downloader.fetch_chapter_body(app, previous)

        # One body in memory at a time: a consumed body must not stay cached for the crawl.
        self.assertEqual(previous.adopted, {})
        self.assertEqual(calls, [])
        self.assertIn("legacy2", self.stored("json/00002.json")["body"])


class EarlyRecordTests(CrawlCase):
    """The record written before the bodies names the file the crawl really uses."""

    def test_an_inserted_chapter_leaves_the_early_names_unchanged(self) -> None:
        self.crawl([chapter(1), chapter(2)], {url(n): body(f"m{n}") for n in (1, 2)})

        _app, calls, early = self.crawl_capturing_early_record(
            [chapter(1), chapter(2, url(3)), chapter(3, url(2))],
            {url(n): body(f"m{n}") for n in (1, 2, 3)},
        )

        self.assertEqual(calls, [url(3)])
        final = {entry.url: entry.body_file for entry in self.record().chapters}
        self.assertEqual(
            {entry["url"]: entry["body_file"] for entry in early["chapters"]}, final
        )

    def test_a_folders_positional_body_keeps_its_name_from_the_first_write(
        self,
    ) -> None:
        # No record at all: the body sits at the position it was written under, and the name
        # must be adopted before the first write, not while the bodies are read.
        (self.source_dir / "json").mkdir(parents=True)
        (self.source_dir / "json" / "00001.json").write_text(
            json.dumps(
                {
                    "id": 1,
                    "url": url(1),
                    "title": "Chapter 1",
                    "body": f"<h1>Chapter 1</h1>{body('legacy')}",
                    "success": True,
                    "images": {},
                }
            ),
            encoding="utf-8",
        )

        _app, calls, early = self.crawl_capturing_early_record(
            [chapter(1)], {url(1): body("fresh")}
        )

        self.assertEqual(calls, [])
        self.assertEqual(early["chapters"][0]["body_file"], "json/00001.json")
        self.assertEqual(self.record().chapters[0].body_file, "json/00001.json")
        self.assertTrue((self.source_dir / "json" / "00001.json").is_file())
        self.assertEqual(len(list((self.source_dir / "json").glob("*.json"))), 1)

    def test_an_unreadable_record_does_not_stop_the_crawl(self) -> None:
        (self.source_dir / "json").mkdir(parents=True)
        (self.source_dir / "meta.json").write_text('{"novel": {', encoding="utf-8")
        (self.source_dir / "json" / "00001.json").write_text(
            json.dumps(
                {
                    "id": 1,
                    "url": url(1),
                    "title": "Chapter 1",
                    "body": f"<h1>Chapter 1</h1>{body('legacy')}",
                    "success": True,
                    "images": {},
                }
            ),
            encoding="utf-8",
        )

        app, calls = self.crawl([chapter(1)], {url(1): body("fresh")})

        self.assertEqual(calls, [])
        self.assertEqual(app.chapters[0].body_file, "json/00001.json")
        self.assertEqual(self.record().chapters[0].body_file, "json/00001.json")


class DuplicateKeyTests(CrawlCase):
    """Two TOC entries on one URL (`wtr-lab.com`: 73 chapters on `102429`) keep their own body."""

    def same_url(self) -> str:
        return NOVEL_URL + "/102429"

    def chapters(self, count: int = 2) -> list[Chapter]:
        return [
            Chapter(id=n, url=self.same_url(), title=f"Chapter {chr(64 + n)}")
            for n in range(1, count + 1)
        ]

    def bodies(self) -> dict[str, Callable[[Chapter], str]]:
        return {self.same_url(): lambda chapter: body(f"dup{chapter.id}")}

    def test_two_chapters_with_one_key_get_their_own_body_files(self) -> None:
        with self.assertLogs("lncrawl.core.downloader", level="WARNING") as logs:
            app, calls = self.crawl(self.chapters(), self.bodies())

        self.assertEqual(len(key_collisions(logs)), 1)
        self.assertEqual(calls, [self.same_url(), self.same_url()])
        first, second = (chapter.body_file for chapter in app.chapters)
        digest = hashlib.sha1(chapter_key(self.same_url()).encode("utf-8")).hexdigest()[
            :16
        ]
        self.assertEqual((first, second), (f"json/{digest}.json", "json/00002.json"))
        self.assertIn("dup1", self.stored(first)["body"])
        self.assertIn("dup2", self.stored(second)["body"])
        record = self.record()
        self.assertEqual(
            [entry.key for entry in record.chapters], ["/novel/102429"] * 2
        )
        self.assertEqual(
            [entry.body_file for entry in record.chapters], [first, second]
        )

    def test_one_warning_per_chapter_that_collides(self) -> None:
        # Three entries on one key: the first takes the key-named file, each of the other two
        # takes its position-named one and says so exactly once.
        with self.assertLogs("lncrawl.core.downloader", level="WARNING") as logs:
            app, calls = self.crawl(self.chapters(3), self.bodies())

        collided = key_collisions(logs)
        self.assertEqual(len(collided), 2)
        self.assertIn("chapter 2", collided[0])
        self.assertIn("chapter 3", collided[1])
        self.assertEqual(
            [chapter.body_file for chapter in app.chapters],
            [
                f"json/{hashlib.sha1(chapter_key(self.same_url()).encode('utf-8')).hexdigest()[:16]}.json",
                "json/00002.json",
                "json/00003.json",
            ],
        )
        self.assertEqual(calls, [self.same_url()] * 3)

    def test_the_second_crawl_reuses_both_files(self) -> None:
        self.crawl(self.chapters(), self.bodies())
        names = [chapter.body_file for chapter in self.record().chapters]

        app, calls = self.crawl(self.chapters(), self.bodies())

        self.assertEqual(calls, [])
        self.assertEqual([chapter.body_file for chapter in app.chapters], names)


class ShortChapterTests(CrawlCase):
    def test_a_chapter_too_short_to_fingerprint_keeps_its_word_count_only(self) -> None:
        short = "<p>" + " ".join(["word"] * 20) + "</p>"
        self.crawl([chapter(1)], {url(1): short})
        entry = self.record().chapters[0]
        self.assertIsNotNone(entry.word_count)
        self.assertIsNone(entry.fingerprint)
        self.assertIsNone(entry.norm_length)

        counted: list[str | None] = []

        def counting(text: str | None) -> int:
            counted.append(text)
            return count_words(text)

        with mock.patch.object(downloader, "count_words", counting):
            _app, calls = self.crawl([chapter(1)], {url(1): body("unused")})

        self.assertEqual(calls, [])
        self.assertEqual(counted, [])
        self.assertEqual(self.record().chapters[0].word_count, entry.word_count)


class ArchiveProbeTests(CrawlCase):
    def archive(self) -> None:
        subprocess.run(
            ["7z", "a", "-bso0", "json.7z", "json"],
            cwd=self.source_dir,
            check=True,
            capture_output=True,
        )

    def test_a_chapter_the_record_does_not_know_costs_no_archive_read(self) -> None:
        if not HAS_7Z:
            self.skipTest("7z not available")
        self.crawl([chapter(1), chapter(2)], {url(n): body(f"m{n}") for n in (1, 2)})
        names = {entry.url: entry.body_file for entry in self.record().chapters}
        self.archive()
        # One loose file went missing (the archive is the only copy left).
        first_name = names[url(1)]
        assert first_name is not None  # narrowing for mypy
        (self.source_dir / first_name).unlink()

        read: list[tuple[str, dict[str, Any] | None]] = []
        real = downloader._read_archive_chapter

        def spy(source_dir: Path, body_file: str) -> dict[str, Any] | None:
            found = real(source_dir, body_file)
            read.append((body_file, found))
            return found

        with mock.patch.object(downloader, "_read_archive_chapter", spy):
            app, calls = self.crawl(
                [chapter(1), chapter(2, url(9)), chapter(3, url(2))],
                {url(n): body(f"m{n}") for n in (1, 2, 9)},
            )

        # The chapter the record knows is served from the archive; the new one is fetched
        # without even looking at it. (Writing that new body then drops the stale archive, as
        # every chapter write does, so the member is only reachable during the crawl.)
        self.assertEqual([name for name, _found in read], [names[url(1)]])
        assert read[0][1] is not None  # narrowing for mypy
        self.assertIn("m1", read[0][1]["body"])
        self.assertEqual(calls, [url(9)])
        self.assertTrue(app.chapters[0].success)
        self.assertTrue(app.chapters[1].success)


class UnreadableRecordTests(CrawlCase):
    """No readable meta.json: the loose key-named bodies are still the chapters' own.

    An unreadable or missing record empties the previous-record lookup, but the bodies on disk
    have not changed: the batch read must try ``chapter.body_file`` anyway, and let
    ``_same_chapter`` (the stored URL) decide the reuse. Gated on the record, a failing
    refetch instead overwrites the stored text with the failure placeholder.
    """

    def test_a_loose_body_is_reused_when_the_record_cannot_be_read(self) -> None:
        self.crawl(
            [chapter(1), chapter(2)], {url(n): body(f"stored{n}") for n in (1, 2)}
        )
        names = {entry.url: entry.body_file for entry in self.record().chapters}
        (self.source_dir / "meta.json").write_text("{ not json", encoding="utf-8")

        # Nothing is served on the second crawl: reusing the stored bodies is the only way
        # the chapters keep their text (a refetch would write the failure placeholder).
        app, calls = self.crawl([chapter(1), chapter(2)], {})

        self.assertEqual(calls, [])
        self.assertEqual(
            [entry.body_file for entry in app.chapters], [names[url(1)], names[url(2)]]
        )
        for number in (1, 2):
            with self.subTest(chapter=number):
                self.assertIn(
                    f"stored{number}", self.stored(names[url(number)])["body"]
                )

    def test_a_loose_body_whose_url_differs_is_not_reused_without_a_record(
        self,
    ) -> None:
        # The proof still decides: a body stored for another URL at the resolved name is a
        # different chapter's text, record or no record.
        self.crawl([chapter(1)], {url(1): body("stored1")})
        name = self.record().chapters[0].body_file
        assert name is not None  # narrowing for mypy
        path = self.source_dir / name
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored["url"] = url(9)
        path.write_text(json.dumps(stored), encoding="utf-8")
        (self.source_dir / "meta.json").write_text("{ not json", encoding="utf-8")

        app, calls = self.crawl([chapter(1)], {url(1): body("fresh1")})

        self.assertEqual(calls, [url(1)])
        self.assertEqual(app.chapters[0].body_file, name)
        fresh = self.stored(name)
        self.assertIn("fresh1", fresh["body"])
        self.assertEqual(fresh["url"], url(1))


class UnsafeBodyNameTests(CrawlCase):
    """A ``body_file`` from a record must not reach outside the source folder."""

    def test_a_record_naming_a_body_outside_the_folder_is_refused(self) -> None:
        self.crawl([chapter(1)], {url(1): body("mine")})
        decoy = self.tmp / "evil.json"
        decoy.write_text(
            json.dumps(
                {
                    "id": 1,
                    "url": url(1),
                    "title": "Chapter 1",
                    "body": "<p>outside</p>",
                    "success": True,
                }
            ),
            encoding="utf-8",
        )
        data = json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
        # The key-named file the refused name falls back to is gone as well, so the crawl has
        # no body to reuse: the refused name must not stand in for one.
        (self.source_dir / data["chapters"][0]["body_file"]).unlink()
        data["chapters"][0]["body_file"] = "../../evil.json"
        (self.source_dir / "meta.json").write_text(json.dumps(data), encoding="utf-8")

        self.refused_crawl()

        self.assertEqual(
            json.loads(decoy.read_text(encoding="utf-8"))["body"], "<p>outside</p>"
        )

    def test_a_record_naming_an_absolute_body_is_refused(self) -> None:
        # The other branch of the write-side guard: a name joined to the folder would be that
        # path itself, and the crawl would clobber a file outside the library.
        decoy = self.tmp / "absolute.json"
        decoy.write_text(json.dumps({"body": "<p>outside</p>"}), encoding="utf-8")
        self.crawl([chapter(1)], {url(1): body("mine")})
        data = json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
        (self.source_dir / data["chapters"][0]["body_file"]).unlink()
        data["chapters"][0]["body_file"] = str(decoy)
        (self.source_dir / "meta.json").write_text(json.dumps(data), encoding="utf-8")

        self.refused_crawl()

        self.assertEqual(
            json.loads(decoy.read_text(encoding="utf-8")), {"body": "<p>outside</p>"}
        )

    def test_a_record_naming_an_option_like_body_is_refused(self) -> None:
        # A leading ``-`` is an option to every ``7z`` call this name would reach.
        self.crawl([chapter(1)], {url(1): body("mine")})
        data = json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
        (self.source_dir / data["chapters"][0]["body_file"]).unlink()
        data["chapters"][0]["body_file"] = "-oall.json"
        (self.source_dir / "meta.json").write_text(json.dumps(data), encoding="utf-8")

        self.refused_crawl()

        self.assertFalse((self.source_dir / "-oall.json").exists())

    def refused_crawl(self) -> tuple[App, list[str]]:
        """The crawl the test just prepared: it warns, fetches, and writes inside ``json/``."""
        with self.assertLogs("lncrawl.core.downloader", level="WARNING") as logs:
            app, calls = self.crawl([chapter(1)], {url(1): body("fresh")})

        self.assertEqual(
            len([line for line in logs.output if "leaves the source folder" in line]), 1
        )
        self.assertEqual(calls, [url(1)])
        assert app.chapters[0].body_file is not None  # narrowing for mypy
        self.assertTrue(app.chapters[0].body_file.startswith("json/"))
        self.assertIn("fresh", self.stored(app.chapters[0].body_file)["body"])
        return app, calls


class SafeBodyNameTests(SimpleTestCase):
    """The branches of the write-side guard itself."""

    def test_an_absolute_name_is_refused(self) -> None:
        for name in (
            "/etc/passwd",
            "\\etc\\passwd",
            "C:\\evil.json",
            "\\\\server\\share\\x.json",
        ):
            with self.subTest(name=name):
                self.assertFalse(downloader._is_safe_body_name(name))

    def test_a_name_an_option_parser_would_eat_is_refused(self) -> None:
        for name in ("-oall.json", "--help", "-json/00001.json"):
            with self.subTest(name=name):
                self.assertFalse(downloader._is_safe_body_name(name))

    def test_an_empty_or_climbing_name_is_refused(self) -> None:
        for name in (
            "",
            None,
            "..",
            "json/../../evil.json",
            "json/00001.json/../x.json",
        ):
            with self.subTest(name=name):
                self.assertFalse(downloader._is_safe_body_name(name))

    def test_a_plain_body_name_is_accepted(self) -> None:
        for name in ("json/00001.json", "json/0123456789abcdef.json"):
            with self.subTest(name=name):
                self.assertTrue(downloader._is_safe_body_name(name))


class SourceLockTests(SimpleTestCase):
    """The bounded acquire of one source lock: a deadline from the environment."""

    def lock_file(self) -> tuple[Path, int]:
        tmp = Path(tempfile.mkdtemp(prefix="lncrawl-lock-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp, os.open(
            tmp / downloader.SOURCE_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644
        )

    def test_a_held_lock_fails_the_acquire_instead_of_waiting(self) -> None:
        tmp, holder = self.lock_file()
        try:
            fcntl.flock(holder, fcntl.LOCK_EX)
            # Through the environment: a fractional budget must not fall back to 120 s.
            with (
                mock.patch.dict(os.environ, {"LNCRAWL_LOCK_TIMEOUT": "0.2"}),
                self.assertRaises(downloader.SourceLockTimeout),
                downloader._source_lock(tmp, shared=True),
            ):
                self.fail("the lock must not be granted while it is held")
        finally:
            fcntl.flock(holder, fcntl.LOCK_UN)
            os.close(holder)

    def test_a_shared_holder_keeps_the_writer_out(self) -> None:
        # The other direction: only the shared acquire was covered above.
        tmp, holder = self.lock_file()
        try:
            fcntl.flock(holder, fcntl.LOCK_SH)
            with (
                mock.patch.dict(os.environ, {"LNCRAWL_LOCK_TIMEOUT": "0.2"}),
                self.assertRaises(downloader.SourceLockTimeout),
                downloader._source_lock(tmp),
            ):
                self.fail("an exclusive hold must wait out a shared reader")
        finally:
            fcntl.flock(holder, fcntl.LOCK_UN)
            os.close(holder)

    def test_the_lock_is_granted_once_it_is_free(self) -> None:
        tmp, holder = self.lock_file()
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def release() -> None:
            time.sleep(0.3)
            fcntl.flock(holder, fcntl.LOCK_UN)

        thread = threading.Thread(target=release)
        thread.start()
        try:
            started = time.monotonic()
            # A generous deadline: the point is that the acquire retries and then wins, not
            # that it gives up (blocking `flock` would pass the old version of this test).
            with (
                mock.patch.dict(os.environ, {"LNCRAWL_LOCK_TIMEOUT": "5"}),
                downloader._source_lock(tmp),
            ):
                waited = time.monotonic() - started
        finally:
            thread.join()
            os.close(holder)

        self.assertGreaterEqual(waited, 0.25)

    def test_a_malformed_lock_timeout_keeps_the_default_and_warns(self) -> None:
        with (
            mock.patch.dict(os.environ, {"LNCRAWL_LOCK_TIMEOUT": "two minutes"}),
            self.assertLogs("lncrawl.core.downloader", level="WARNING") as logs,
        ):
            timeout = downloader._lock_timeout()

        self.assertEqual(timeout, downloader.SOURCE_LOCK_TIMEOUT)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("LNCRAWL_LOCK_TIMEOUT='two minutes'", logs.output[0])


class LockedSourceCrawlTests(CrawlCase):
    """A source locked for the whole crawl fails the crawl, and nothing claims it succeeded."""

    def test_a_lock_held_for_the_whole_crawl_fails_it(self) -> None:
        app, calls = self.make_app([chapter(1)], {url(1): body("one")})
        holder = os.open(
            self.source_dir / downloader.SOURCE_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644
        )
        try:
            fcntl.flock(holder, fcntl.LOCK_EX)
            # The read of the first body's file is where it has to surface: swallowed
            # here, the crawl would import a source it could not read as a fresh one.
            with (
                mock.patch.dict(os.environ, {"LNCRAWL_LOCK_TIMEOUT": "0.2"}),
                self.assertRaises(downloader.SourceLockTimeout),
            ):
                app.start_download()
        finally:
            fcntl.flock(holder, fcntl.LOCK_UN)
            os.close(holder)

        self.assertEqual(calls, [])
        # The record written before the bodies is the one left behind, and it is incomplete.
        record = read_record(
            json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
        )
        self.assertFalse(record.crawl.completed)
        self.assertFalse((self.source_dir / "json").exists())


class BodyFileNameTests(CrawlCase):
    def test_a_new_body_is_named_by_its_key_not_by_its_position(self) -> None:
        app, calls = self.crawl([chapter(1)], {url(1): body("one")})

        digest = hashlib.sha1(chapter_key(url(1)).encode("utf-8")).hexdigest()[:16]
        self.assertEqual(calls, [url(1)])
        self.assertEqual(app.chapters[0].body_file, f"json/{digest}.json")
        self.assertTrue((self.source_dir / "json" / f"{digest}.json").is_file())
        self.assertFalse((self.source_dir / "json" / "00001.json").exists())

    def test_a_new_body_is_indexed_by_the_sources_own_key_override(self) -> None:
        class IdSite(Site):
            @staticmethod
            def chapter_key(url: str) -> str:
                return "id:" + url.rsplit("-", 1)[-1]

        calls: list[str] = []
        crawler = IdSite({url(7): body("seven")}, calls, workers=1)
        crawler.novel_url = NOVEL_URL
        crawler.novel_title = "A Novel"
        crawler.chapters = [chapter(1, url(7))]
        os.makedirs(self.source_dir, exist_ok=True)
        novel_info.format_novel(crawler)
        app = App()
        app.crawler = crawler
        app.output_path = str(self.source_dir)
        app.chapters = crawler.chapters[:]

        app.start_download()

        digest = hashlib.sha1(b"id:7").hexdigest()[:16]
        self.assertEqual(calls, [url(7)])
        self.assertEqual(app.chapters[0].body_file, f"json/{digest}.json")
        # The key in the record is the source's own, so the next crawl finds the same file.
        self.assertEqual(self.record().chapters[0].key, "id:7")

    def test_the_record_written_before_the_bodies_already_names_every_body(
        self,
    ) -> None:
        # A crawl killed after its first write must leave a readable record for what it wrote.
        app, calls = self.make_app([chapter(1), chapter(2)], {})

        downloader.prepare_chapter_bodies(app)
        novel_info.save_metadata(app)

        record = self.record()
        self.assertEqual(calls, [])
        self.assertEqual(
            [entry.body_file for entry in record.chapters],
            [app.chapters[0].body_file, app.chapters[1].body_file],
        )
        for entry in record.chapters:
            assert entry.body_file is not None  # narrowing for mypy
            self.assertTrue(entry.body_file.startswith("json/"))
            # Nothing was downloaded yet, so no chapter claims values it does not have.
            self.assertIsNone(entry.word_count)
            self.assertIsNone(entry.fingerprint)
        self.assertFalse(record.crawl.completed)


class InsertedChapterTests(CrawlCase):
    """The site inserts a chapter mid-list: positions shift, bodies do not."""

    def setUp(self) -> None:
        super().setUp()
        self.bodies = {url(n): body(f"marker{n}") for n in (1, 2, 3, 4)}
        self.first, first_calls = self.crawl(
            [chapter(1), chapter(2), chapter(3)], self.bodies
        )
        self.assertEqual(len(first_calls), 3)
        self.first_files = {c.url: c.body_file for c in self.first.chapters}

    def insert(self) -> tuple[App, list[str]]:
        """The same source again, one chapter inserted at position 2."""
        app, calls = self.crawl(
            [chapter(1), chapter(2, url(4)), chapter(3, url(2)), chapter(4, url(3))],
            self.bodies,
        )
        return app, calls

    def test_only_the_inserted_chapter_is_downloaded(self) -> None:
        app, calls = self.insert()

        self.assertEqual(calls, [url(4)])
        self.assertEqual(len(app.chapters), 4)

    def test_every_chapter_reads_its_own_body_through_its_body_file(self) -> None:
        _app, _ = self.insert()

        record = self.record()
        self.assertEqual(
            [entry.url for entry in record.chapters], [url(1), url(4), url(2), url(3)]
        )
        for entry in record.chapters:
            with self.subTest(url=entry.url):
                stored = self.stored(entry.body_file)
                self.assertIsNotNone(stored)
                self.assertIn(f"marker{entry.url.rsplit('-', 1)[-1]}", stored["body"])
        # The chapters after the insertion keep the file their key named, not the one their
        # new position would name: that is what would otherwise read another chapter's body.
        self.assertEqual(record.chapters[2].body_file, self.first_files[url(2)])
        self.assertEqual(record.chapters[3].body_file, self.first_files[url(3)])
        for position in (1, 2, 3, 4):
            self.assertFalse(
                (self.source_dir / "json" / f"{position:05}.json").exists()
            )

    def test_the_record_is_complete_for_the_shifted_chapters(self) -> None:
        _app, _ = self.insert()

        record = self.record()
        self.assertTrue(record.crawl.completed)
        for entry in record.chapters:
            with self.subTest(url=entry.url):
                self.assertTrue(entry.body_file)
                self.assertIsNotNone(entry.word_count)
                self.assertIsNotNone(entry.fingerprint)
                self.assertIsNotNone(entry.norm_length)
        # The key, not the position, is what the next crawl matches on.
        keys = {entry.key for entry in record.chapters}
        self.assertEqual(keys, {chapter_key(url(n)) for n in (1, 2, 3, 4)})


class StatsReuseTests(CrawlCase):
    def test_an_unchanged_body_keeps_its_values_instead_of_recomputing_them(
        self,
    ) -> None:
        chapters = [chapter(1), chapter(2), chapter(3)]
        bodies = {url(n): body(f"marker{n}") for n in (1, 2, 3)}
        self.crawl(chapters, bodies)
        before = {entry.url: entry for entry in self.record().chapters}

        # The words and the hash are not taken again for a body that did not change.
        seen: list[tuple[str, str | None]] = []

        def spy(
            kind: str, compute: Callable[[str | None], Any]
        ) -> Callable[[str | None], Any]:
            def counted(text: str | None) -> Any:
                seen.append((kind, text))
                return compute(text)

            return counted

        with (
            mock.patch.object(downloader, "count_words", spy("words", count_words)),
            mock.patch.object(downloader, "fingerprint", spy("hash", fingerprint)),
        ):
            _app, calls = self.crawl(
                [
                    chapter(1),
                    chapter(2, url(9)),
                    chapter(3, url(2)),
                    chapter(4, url(3)),
                ],
                {**bodies, url(9): body("marker9")},
            )

        self.assertEqual(calls, [url(9)])
        # Only the chapter that was downloaded is counted and hashed.
        recounted = [text for _kind, text in seen if "marker9" not in (text or "")]
        self.assertEqual(recounted, [])
        after = {entry.url: entry for entry in self.record().chapters}
        for url_ in (url(1), url(2), url(3)):
            with self.subTest(url=url_):
                self.assertEqual(after[url_].word_count, before[url_].word_count)
                self.assertEqual(after[url_].fingerprint, before[url_].fingerprint)
                self.assertEqual(after[url_].norm_length, before[url_].norm_length)
        self.assertIsNotNone(after[url(9)].fingerprint)


class PlaceholderTests(CrawlCase):
    def test_a_placeholder_chapter_carries_no_word_count_or_fingerprint(self) -> None:
        _app, calls = self.crawl([chapter(1), chapter(2)], {url(1): body("one")})

        self.assertEqual(calls, [url(1), url(2)])
        record = self.record()
        entries = {entry.url: entry for entry in record.chapters}
        real, placeholder = entries[url(1)], entries[url(2)]
        self.assertTrue(real.body_file)
        self.assertEqual(
            real.word_count, count_words(self.stored(real.body_file)["body"])
        )
        self.assertIsNotNone(real.fingerprint)
        self.assertIsNotNone(real.norm_length)
        # The file exists (the crawler writes the placeholder line), the values do not.
        assert placeholder.body_file is not None  # narrowing for mypy
        self.assertTrue((self.source_dir / placeholder.body_file).is_file())
        self.assertIsNone(placeholder.word_count)
        self.assertIsNone(placeholder.fingerprint)
        self.assertIsNone(placeholder.norm_length)


class PreviousRecordLookupTests(CrawlCase):
    def write_previous(
        self, meta: dict[str, Any], files: dict[str, dict[str, Any]]
    ) -> None:
        (self.source_dir / "json").mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (self.source_dir / "json" / name).write_text(
                json.dumps(data), encoding="utf-8"
            )
        (self.source_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def test_a_v2_entry_is_matched_by_url_and_keeps_its_position_named_file(
        self,
    ) -> None:
        stored: dict[str, Any] = {
            "id": 7,
            "url": url(1),
            "title": "Chapter 1",
            "body": f"<h1>Chapter 1</h1>{body('legacy')}",
            "success": True,
            "images": {},
        }
        self.write_previous(
            {
                "novel": {
                    "title": "A Novel",
                    "url": NOVEL_URL,
                    "chapters": [{"id": 7, "url": url(1), "title": "Chapter 1"}],
                }
            },
            {"00007.json": stored},
        )

        app, calls = self.crawl([chapter(1)], {url(1): body("fresh")})

        self.assertEqual(calls, [])
        self.assertEqual(app.chapters[0].body_file, "json/00007.json")
        # A v2 meta.json holds no values for the body, so they are taken once here.
        self.assertEqual(app.chapters[0].word_count, count_words(stored["body"]))
        self.assertIsNotNone(app.chapters[0].fingerprint)
        self.assertEqual(self.record().chapters[0].body_file, "json/00007.json")

    def test_a_v3_entry_is_matched_by_key_even_when_the_url_moved(self) -> None:
        # Same key, new domain: the key is the identity, so the body is reused in place.
        self.crawl([chapter(1)], {url(1): body("one")})
        name = self.record().chapters[0].body_file

        moved = NOVEL_URL.replace("stub.invalid", "mirror.invalid") + "/chapter-1"
        app, calls = self.crawl(
            [Chapter(id=1, url=moved, title="Chapter 1")], {moved: body("moved")}
        )

        self.assertEqual(calls, [])
        self.assertEqual(chapter_key(moved), chapter_key(url(1)))
        self.assertEqual(app.chapters[0].body_file, name)
        self.assertIn("one", self.stored(name)["body"])

    def test_a_positional_file_with_another_url_is_not_reused(self) -> None:
        # No record at all, and the file at this position belongs to another chapter.
        stored = {
            "id": 1,
            "url": url(2),
            "title": "Chapter 2",
            "body": f"<h1>Chapter 2</h1>{body('other')}",
            "success": True,
            "images": {},
        }
        (self.source_dir / "json").mkdir(parents=True, exist_ok=True)
        (self.source_dir / "json" / "00001.json").write_text(
            json.dumps(stored), encoding="utf-8"
        )

        app, calls = self.crawl([chapter(1)], {url(1): body("mine")})

        self.assertEqual(calls, [url(1)])
        self.assertEqual(
            app.chapters[0].body_file, downloader._key_body_file(chapter_key(url(1)), 1)
        )
        self.assertIn("mine", self.stored(app.chapters[0].body_file)["body"])

    def test_a_v3_entry_without_a_body_file_does_not_vouch_for_the_key_named_file(
        self,
    ) -> None:
        # A v3 record whose entry names no body_file (a transplanted or hand-edited record):
        # the name resolution falls back to the key-named file, which a previous crawl of
        # another chapter wrote. The entry vouches for nothing about that file's contents, so
        # the stored body still has to be this chapter's.
        self.crawl([chapter(1)], {url(1): body("one")})
        stored_name = self.record().chapters[0].body_file
        self.assertEqual(stored_name, downloader._key_body_file(chapter_key(url(1)), 1))
        data = json.loads((self.source_dir / "meta.json").read_text(encoding="utf-8"))
        del data["chapters"][0]["body_file"]
        (self.source_dir / "meta.json").write_text(json.dumps(data), encoding="utf-8")

        # The same key on a moved domain: the file still holds chapter 1's body, and this is
        # a different chapter of the source.
        moved = NOVEL_URL.replace("stub.invalid", "mirror.invalid") + "/chapter-1"
        self.assertEqual(chapter_key(moved), chapter_key(url(1)))
        app, calls = self.crawl(
            [Chapter(id=1, url=moved, title="Chapter 9")], {moved: body("fresh")}
        )

        self.assertEqual(calls, [moved])
        self.assertEqual(app.chapters[0].body_file, stored_name)
        self.assertIn("fresh", self.stored(stored_name)["body"])
        self.assertNotIn("one", self.stored(stored_name)["body"])

    def test_a_v3_entry_whose_key_changed_is_matched_by_url_not_by_position(
        self,
    ) -> None:
        class Keyed(Site):
            """The same chapter under another key: the record's URL still names it."""

            @staticmethod
            def chapter_key(url: str) -> str:
                return "id:" + url.rsplit("-", 1)[-1]

        self.crawl([chapter(1)], {url(1): body("one")})
        name = self.record().chapters[0].body_file
        self.assertNotEqual(chapter_key(url(1)), "id:1")
        # A file at this chapter's position, holding another chapter's body: a positional
        # fallback would adopt it (its URL disagrees) and lose the body already on disk.
        decoy = {
            "id": 1,
            "url": url(2),
            "title": "Chapter 2",
            "body": f"<h1>Chapter 2</h1>{body('other')}",
            "success": True,
            "images": {},
        }
        (self.source_dir / "json" / "00001.json").write_text(
            json.dumps(decoy), encoding="utf-8"
        )

        app, calls = self.crawl([chapter(1)], {url(1): body("fresh")}, site=Keyed)

        # Reused by URL, in the file the previous record named: no fetch, no rename.
        self.assertEqual(calls, [])
        self.assertEqual(app.chapters[0].body_file, name)
        self.assertIn("one", self.stored(name)["body"])
        self.assertFalse(
            (self.source_dir / downloader._key_body_file("id:1", 1)).exists()
        )
        self.assertIn("other", self.stored("json/00001.json")["body"])
        record = self.record()
        self.assertEqual(record.chapters[0].key, "id:1")
        self.assertEqual(record.chapters[0].body_file, name)

    def test_a_v2_entry_whose_title_changed_keeps_its_body_and_gets_the_new_title(
        self,
    ) -> None:
        stored = {
            "id": 1,
            "url": url(1),
            "title": "Old name",
            "body": f"<h1>Old name</h1>{body('legacy')}",
            "success": True,
            "images": {},
        }
        self.write_previous(
            {
                "novel": {
                    "title": "A Novel",
                    "url": NOVEL_URL,
                    "chapters": [{"id": 1, "url": url(1), "title": "Old name"}],
                }
            },
            {"00001.json": stored},
        )

        # Position and URL unchanged, only the title is new: the URL is the identity left.
        app, calls = self.crawl(
            [Chapter(id=1, url=url(1), title="Chapter 1")], {url(1): body("fresh")}
        )

        self.assertEqual(calls, [])
        self.assertEqual(app.chapters[0].body_file, "json/00001.json")
        data = json.loads(
            (self.source_dir / "json" / "00001.json").read_text(encoding="utf-8")
        )
        self.assertEqual(data["title"], "Chapter 1")
        self.assertTrue(data["body"].startswith("<h1>Chapter 1</h1>"))
        self.assertNotIn("Old name", data["body"])
        # A v2 entry carries no values for the body, so they are taken again over the new <h1>.
        self.assertEqual(data["word_count"], count_words(data["body"]))
        self.assertIsNotNone(data["fingerprint"])
        self.assertIsNotNone(data["norm_length"])


class ArchivedBodyTests(CrawlCase):
    def archive(self) -> None:
        subprocess.run(
            ["7z", "a", "-bso0", "json.7z", "json"],
            cwd=self.source_dir,
            check=True,
            capture_output=True,
        )
        shutil.rmtree(self.source_dir / "json")

    def test_a_reused_body_inside_an_archive_is_found_and_named_not_extracted(
        self,
    ) -> None:
        if not HAS_7Z:
            self.skipTest("7z not available")
        chapters = [chapter(1), chapter(2), chapter(3)]
        bodies = {url(n): body(f"marker{n}") for n in (1, 2, 3)}
        self.crawl(chapters, bodies)
        names = {c.url: c.body_file for c in self.record().chapters}
        self.archive()
        self.assertFalse((self.source_dir / "json").exists())

        _app, calls = self.crawl(chapters, bodies)

        self.assertEqual(calls, [])
        self.assertFalse((self.source_dir / "json").exists())
        self.assertTrue((self.source_dir / "json.7z").is_file())
        record = self.record()
        for entry in record.chapters:
            with self.subTest(url=entry.url):
                self.assertEqual(entry.body_file, names[entry.url])
                self.assertIn(
                    f"marker{entry.url.rsplit('-', 1)[-1]}",
                    self.stored(entry.body_file)["body"],
                )

    def test_an_archived_body_is_written_under_its_own_name_when_the_site_changes_it(
        self,
    ) -> None:
        if not HAS_7Z:
            self.skipTest("7z not available")
        self.crawl([chapter(1)], {url(1): body("old")})
        name = self.record().chapters[0].body_file
        self.archive()

        # A source version bump refetches it; the write restores the archive and keeps the name.
        class Bumped(Site):
            version = 2

        calls: list[str] = []
        crawler = Bumped({url(1): body("new")}, calls)
        crawler.novel_url = NOVEL_URL
        crawler.novel_title = "A Novel"
        crawler.chapters = [chapter(1)]
        novel_info.format_novel(crawler)
        app = App()
        app.crawler = crawler
        app.output_path = str(self.source_dir)
        app.chapters = crawler.chapters[:]

        app.start_download()

        self.assertEqual(calls, [url(1)])
        self.assertEqual(app.chapters[0].body_file, name)
        self.assertFalse((self.source_dir / "json.7z").exists())
        self.assertIn("new", self.stored(name)["body"])
