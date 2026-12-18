"""EPUB builds run as background jobs; the download endpoints only serve or queue."""

import os
import shutil
import subprocess
import zipfile
from decimal import Decimal
from typing import Any, cast
from unittest.mock import patch

from django.urls import reverse

from lncrawler_api.models import Chapter, ExternalSource, Job, NovelFromSource
from lncrawler_api.services import epub_service
from lncrawler_api.services.epub_service import (
    cached_epub,
    enqueue_epub_job,
    epub_job_key,
    parse_epub_job_key,
    run_epub_job,
)
from lncrawler_api.tests.helpers import MergeTestCase, make_novel
from lncrawler_api.utils import chapter_utils
from lncrawler_api.utils.chapter_access import body_path
from lncrawler_api.utils.chapter_utils import SourceLockTimeout


class EpubJobTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.novel = make_novel(title="Book", slug="book", novel_path="book")
        self.source = self.make_source(
            self.novel,
            ExternalSource.objects.create(source_name="site"),
            "Book",
            "http://site/book",
            "book",
            "site",
            chapters=2,
        )
        self.source_path = cast(str, self.source.absolute_source_path)
        self.source.chapters.update(has_content=True)

    def _url(self, name: str) -> str:
        return reverse(f"api:{name}", args=[self.novel.slug, self.source.source_slug])

    def test_job_key_round_trip(self) -> None:
        self.assertEqual(parse_epub_job_key(epub_job_key(7)), (7, None))
        self.assertEqual(parse_epub_job_key(epub_job_key(7, 3)), (7, 3))
        with self.assertRaises(ValueError):
            parse_epub_job_key("harvest:x")

    def test_enqueue_reuses_active_job(self) -> None:
        first = enqueue_epub_job(self.source)
        self.assertEqual(enqueue_epub_job(self.source).id, first.id)
        # A different volume is a different build.
        self.assertNotEqual(enqueue_epub_job(self.source, 1).id, first.id)

        first.update_status(Job.STATUS_DOWNLOAD_COMPLETED)
        self.assertNotEqual(enqueue_epub_job(self.source).id, first.id)

    def test_prepare_queues_then_reports_ready(self) -> None:
        response = self.client.post(self._url("prepare_source_epub"))
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["state"], "pending")
        job_id = response.json()["job"]["id"]

        run_epub_job(job_id, epub_job_key(self.source.id))

        job = Job.objects.get(id=job_id)
        self.assertEqual(job.status, Job.STATUS_DOWNLOAD_COMPLETED)
        self.assertEqual(job.progress, 2)
        self.assertEqual(job.total_items, 2)
        assert job.output_path is not None
        self.assertTrue(zipfile.is_zipfile(job.output_path))

        response = self.client.post(self._url("prepare_source_epub"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"state": "ready", "job": None})

    def test_download_queues_when_not_cached_and_serves_when_fresh(self) -> None:
        response = self.client.get(self._url("download_source_epub"))
        self.assertEqual(response.status_code, 202)
        job = Job.objects.get(id=response.json()["job"]["id"])
        self.assertEqual(job.job_type, Job.JOB_TYPE_EPUB)

        assert job.query is not None
        run_epub_job(job.id, job.query)
        self.assertIsNotNone(cached_epub(self.source))

        response = self.client.get(self._url("download_source_epub"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/epub+zip")

    def test_invalid_volume_is_rejected(self) -> None:
        response = self.client.get(self._url("download_source_epub") + "?volume=abc")
        self.assertEqual(response.status_code, 400)
        response = self.client.post(self._url("prepare_source_epub") + "?volume=abc")
        self.assertEqual(response.status_code, 400)

    def test_no_chapters_is_404_and_job_failure_is_recorded(self) -> None:
        self.source.chapters.update(has_content=False)
        response = self.client.post(self._url("prepare_source_epub"))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Job.objects.filter(job_type=Job.JOB_TYPE_EPUB).exists())

        job = Job.objects.create(
            job_type=Job.JOB_TYPE_EPUB, query=epub_job_key(self.source.id)
        )
        assert job.query is not None
        run_epub_job(job.id, job.query)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        assert job.error_message is not None
        self.assertIn("No downloadable chapters", job.error_message)

    def test_epub_jobs_hidden_from_job_list(self) -> None:
        enqueue_epub_job(self.source)
        response = self.client.get(reverse("api:list_jobs"))
        self.assertEqual(response.json()["results"], [])

    def test_epub_includes_cover_and_chapter_images(self) -> None:
        import json

        root = self.source_path
        os.makedirs(os.path.join(root, "images"), exist_ok=True)
        with open(os.path.join(root, "images", "abc.jpg"), "wb") as f:
            f.write(b"img")
        with open(os.path.join(root, "cover.png"), "wb") as f:
            f.write(b"cover")
        self.source.cover_file = "cover.png"
        self.source.save(update_fields=["cover_file"])
        chapter_file = os.path.join(root, "json", "00001.json")
        with open(chapter_file, encoding="utf-8") as f:
            data = json.load(f)
        data["body"] = '<p>Hi</p><img src="images/abc.jpg"><img src="http://x/y.jpg">'
        with open(chapter_file, "w", encoding="utf-8") as f:
            json.dump(data, f)

        path, _ = enqueue_and_build(self.source)
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            self.assertIn("OEBPS/images/cover.png", names)
            self.assertIn("OEBPS/cover.xhtml", names)
            self.assertIn("OEBPS/images/abc.jpg", names)
            opf = zf.read("OEBPS/content.opf").decode()
            chapter = zf.read("OEBPS/text/chapter_00001.xhtml").decode()
        self.assertIn('properties="cover-image"', opf)
        self.assertIn('media-type="image/png"', opf)
        self.assertIn('<meta name="cover" content="cover-image"/>', opf)
        self.assertIn('<itemref idref="cover"/>', opf)
        self.assertIn('src="../images/abc.jpg"', chapter)
        self.assertIn('src="http://x/y.jpg"', chapter)

    def test_epub_reads_archived_bodies_in_one_streamed_pass(self) -> None:
        if not shutil.which("7z"):
            self.skipTest("7z not available")
        root = self.source_path
        subprocess.run(
            ["7z", "a", "-bso0", "json.7z", "json"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        shutil.rmtree(os.path.join(root, "json"))

        with patch.object(
            epub_service,
            "iter_source_chapters",
            wraps=chapter_utils.iter_source_chapters,
        ) as stream:
            path, _ = enqueue_and_build(self.source)

        with zipfile.ZipFile(path) as zf:
            first = zf.read("OEBPS/text/chapter_00001.xhtml").decode()
            second = zf.read("OEBPS/text/chapter_00002.xhtml").decode()
        self.assertIn("word word", first)
        self.assertIn("word word", second)
        self.assertEqual(stream.call_count, 1)
        self.assertFalse(os.path.exists(os.path.join(root, "json")))

    def test_the_build_reads_every_chapter_column_it_needs_in_one_query(self) -> None:
        """``_chapter_queryset`` is a ``.only(...)``: a column the build reads must be in it.

        The label reads ``number`` and the body read ``body_ref``, so a
        missing column is one deferred query **per chapter** (measured: 3 chapters, 3 extra
        queries); this pins both, and fails if either is dropped from the ``.only``.
        """
        self.source.chapters.filter(chapter_id=1).update(
            number=Decimal("5.50"), title="The Fool"
        )

        with self.assertNumQueries(1):
            chapters = epub_service._select_chapters(self.source, None)
            labels = [
                epub_service._chapter_title(ch, self.source.language) for ch in chapters
            ]
            names = [body_path(ch) for ch in chapters]

        self.assertEqual(len(chapters), 2)
        self.assertEqual(names, ["json/00001.json", "json/00002.json"])
        self.assertEqual(labels[0], "5.5. The Fool")

    def test_a_key_named_body_reaches_the_epub(self) -> None:
        """A v3 body is ``json/<sha1(key)[:16]>.json``, not named after its position."""
        if not shutil.which("7z"):
            self.skipTest("7z not available")
        import json

        root = self.source_path
        name = "0123456789abcdef.json"
        with open(os.path.join(root, "json", name), "w", encoding="utf-8") as f:
            json.dump({"title": "c1", "body": "key named words"}, f)
        Chapter.objects.filter(novel_from_source=self.source, chapter_id=1).update(
            body_ref=f"json/{name}"
        )
        subprocess.run(
            ["7z", "a", "-bso0", "json.7z", "json"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        shutil.rmtree(os.path.join(root, "json"))

        path, _ = enqueue_and_build(self.source)

        with zipfile.ZipFile(path) as zf:
            key_named = zf.read("OEBPS/text/chapter_00001.xhtml").decode()
            position_named = zf.read("OEBPS/text/chapter_00002.xhtml").decode()
        # Both shapes come out of the same streamed pass: the key-named v3 body and the
        # position-named legacy one.
        self.assertIn("key named words", key_named)
        self.assertIn("word word", position_named)

    def test_epub_metadata_title_page_landmarks_and_volumes(self) -> None:
        from xml.dom import minidom

        from lncrawler_api.models import Tag

        self.source.synopsis = "Line one\nLine & two"
        self.source.language = "ar"
        self.source.save(update_fields=["synopsis", "language"])
        self.source.tags.add(Tag.objects.create(name="Fantasy"))
        self.source.chapters.filter(chapter_id=2).update(
            volume=1, volume_title="Second"
        )

        path, _ = enqueue_and_build(self.source)
        with zipfile.ZipFile(path) as zf:
            parsed = {
                n: zf.read(n).decode()
                for n in zf.namelist()
                if n.endswith((".xhtml", ".opf"))
            }
        for text in parsed.values():
            minidom.parseString(text.encode())  # noqa: S318 -- the test feeds a hostile document to prove it is refused (well-formed XML here)
        opf = parsed["OEBPS/content.opf"]
        self.assertIn("<dc:description>Line one\nLine &amp; two</dc:description>", opf)
        self.assertIn("<dc:subject>Fantasy</dc:subject>", opf)
        self.assertIn('page-progression-direction="rtl"', opf)
        self.assertIn("Line &amp; two", parsed["OEBPS/titlepage.xhtml"])
        nav = parsed["OEBPS/nav.xhtml"]
        self.assertIn('epub:type="landmarks"', nav)
        self.assertIn('<ol><li><a href="text/chapter_00002.xhtml">Chapter 2', nav)
        self.assertIn("<h1>Chapter 1</h1>", parsed["OEBPS/text/chapter_00001.xhtml"])
        self.assertIn('dir="rtl"', parsed["OEBPS/text/chapter_00001.xhtml"])

    def test_a_corrupt_archive_fails_the_epub_with_one_warning(self) -> None:
        if not shutil.which("7z"):
            self.skipTest("7z not available")
        root = self.source_path
        subprocess.run(
            ["7z", "a", "-mx=0", "-bso0", "json.7z", "json"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        shutil.rmtree(os.path.join(root, "json"))
        archive = os.path.join(root, "json.7z")
        with open(archive, "rb") as handle:
            data = handle.read()
        offset = data.index(b"word")
        with open(archive, "wb") as handle:
            handle.write(data[:offset] + b"X" + data[offset + 1 :])
        job = enqueue_epub_job(self.source)

        with self.assertLogs("lncrawler_api", "WARNING") as caught:
            assert job.query is not None
            run_epub_job(job.id, job.query)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        self.assertEqual(len(caught.records), 1)
        self.assertIn("json.7z", caught.records[0].getMessage())

    def test_a_source_lock_timeout_is_not_recorded_as_a_permanent_failure(self) -> None:
        """A crawl compressing the source holds the lock; the job must stay retryable."""
        job = enqueue_epub_job(self.source)

        with (
            patch.object(
                epub_service, "get_or_build_epub", side_effect=SourceLockTimeout("busy")
            ),
            self.assertRaises(SourceLockTimeout),
        ):
            assert job.query is not None
            run_epub_job(job.id, job.query)

        job.refresh_from_db()
        self.assertNotEqual(job.status, Job.STATUS_FAILED)

    def test_prune_removes_only_expired_files(self) -> None:
        from django.core.management import call_command

        path, _ = enqueue_and_build(self.source)
        with open(os.devnull, "w") as devnull:
            call_command("prune_epub_cache", stdout=devnull)
        self.assertTrue(os.path.exists(path))

        old = os.path.getmtime(path) - 3 * 24 * 3600
        os.utime(path, (old, old))
        with open(os.devnull, "w") as devnull:
            call_command("prune_epub_cache", stdout=devnull)
        self.assertFalse(os.path.exists(path))


def enqueue_and_build(source: NovelFromSource) -> tuple[str, Any]:
    job = enqueue_epub_job(source)
    assert job.query is not None
    run_epub_job(job.id, job.query)
    job.refresh_from_db()
    assert job.output_path is not None
    assert job.output_files is not None
    return job.output_path, job.output_files[0]
