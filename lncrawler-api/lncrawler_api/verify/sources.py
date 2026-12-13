"""Finding what a `verify` run should look at, and running one live crawl.

Offline, `<source>` names a record: a `meta.json`, the novel folder that holds it, or a
source name (`cyrisia.com`, `www.fanfiktion.de`) looked up in the library. Live, `<source>`
names a crawler: a source file, a source key, or the URL of a novel.

The live half is deliberately thin. It drives the crawler the way the downloader does
(`initialize`, `read_novel_info`, `format_novel`), asks it for a novel when none was given
(`browse_novels`, then `search_novel`), then reads the first, middle and last chapter body
and the cover. The record comes from the v2 adapter, the same one a crawl uses — a v3
source writes its own record, and `verify` reads it from disk instead.
"""

import importlib.util
import json
import os
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from django.conf import settings

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()

from lncrawl.core.crawler import Crawler
from lncrawl.core.novel_info import format_novel
from lncrawl.core.record import Record
from lncrawl.core.sources import get_crawler_by_url, load_sources, prepare_crawler
from lncrawl.legacy_v2.adapter import adapt_crawler
from lncrawler_api.verify.bodies import Bodies, sample_indexes
from lncrawler_api.verify.checks import Cover

# How many browse results the `browse` check asks for: one is enough, a handful also
# gives the run a novel to crawl when no `--url` was passed.
BROWSE_LIMIT = 10


class VerifyError(Exception):
    """The run could not be made at all (no record, no source, no novel URL): exit 2."""


def library() -> Path:
    """The library root the dev and prod crawls share (`LNCRAWL_OUTPUT_PATH`)."""
    return Path(settings.LNCRAWL_OUTPUT_PATH)


def normalize_source(name: str) -> str:
    """A source name comparable to a library folder.

    Delegates to the one implementation (`utils.lncrawler_paths.normalize_source_name`:
    sanitize, lower-case, strip a leading ``www.``) instead of a third variant that
    stripped ``www.`` anywhere in the name.
    """
    from lncrawler_api.utils.lncrawler_paths import normalize_source_name

    return normalize_source_name(name or "")


def find_record(source: str) -> Path:
    """The `meta.json` a source spec names: a file, a novel folder, or a source name.

    A source name is matched against the folder names under the library, which are the
    sanitized hosts (`www.fanfiktion.de`); ``fanfiktion.de`` matches it too. When several
    novels were crawled from one source, the longest table of contents is verified (that is
    the one most likely to expose a parse or ordering bug), with the path as the tie-break.
    """
    path = Path(str(source)).expanduser()
    if path.is_dir():
        candidate = path / "meta.json"
        if not candidate.is_file():
            raise VerifyError(f"{path} holds no meta.json")
        return candidate
    if path.is_file():
        return path
    wanted = normalize_source(source)
    candidates = [
        candidate
        for candidate in sorted(library().glob("*/*/meta.json"))
        if normalize_source(candidate.parent.name) == wanted
    ]
    if not candidates:
        raise VerifyError(f"no record for {source!r} under {library()}")
    return max(
        candidates, key=lambda candidate: (_chapter_count(candidate), str(candidate))
    )


def _chapter_count(path: Path) -> int:
    """How many chapters a record file lists, 0 when it cannot be read (a tie-break only)."""
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return 0
    chapters = meta.get("chapters")
    return len(chapters) if isinstance(chapters, list) else 0


def build_crawler_class(source: str, name: str | None = None) -> type[Crawler]:
    """The `Crawler` subclass a live run drives: a source file, a key or a URL."""
    path = Path(str(source)).expanduser()
    if path.is_file() and path.suffix == ".py":
        return _class_from_file(path, name)
    cls = _class_from_registry(source)
    if cls is None:
        raise VerifyError(f"no source matches {source!r}")
    return cls


def _load_class_from_file(path: str, name: str | None = None) -> type[Crawler]:
    """The `Crawler` subclass a source file defines, loaded from that file alone.

    This is what `verify --live <file.py>` needs: a source file that is not in the
    registry must still be runnable on its own, so the file is imported as its own
    module and the classes are filtered by `__module__` — a file that imports a base
    crawler does not hand that base back. Returns the first such class, or the one
    `name` names; raises `RuntimeError` when the file defines none.
    """
    module_name = "verify_" + os.path.basename(str(path)).replace(".py", "")
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load a crawler class from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    classes = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, Crawler)
        and value is not Crawler
        and value.__module__ == module.__name__
        and (name is None or value.__name__ == name)
    ]
    if not classes:
        raise RuntimeError(f"No Crawler subclass found in {path}")
    return classes[0]


def _class_from_file(path: Path, name: str | None = None) -> type[Crawler]:
    """The first (or the named) `Crawler` subclass a source file defines.

    See `_load_class_from_file`: the file is imported as its own module and the
    classes are filtered by `__module__`, so a file that imports a base crawler does
    not hand that base back, because a source file must stay runnable on its own.
    A file with no such class is a run that could not be made (`VerifyError`).
    """
    try:
        return _load_class_from_file(str(path), name)
    except RuntimeError as error:
        raise VerifyError(str(error)) from error


def _module_name(cls: Any) -> str:
    """A source's path under `sources/` without the suffix (``en/w/witchculttranslation``)."""
    path = getattr(cls, "file_path", "") or ""
    marker = os.sep + "sources" + os.sep
    if marker in path:
        path = path.split(marker, 1)[1]
    path = path.removesuffix(".py")
    return normalize_source(cast(str, path))


def _class_from_registry(source: str) -> type[Crawler] | None:
    """The registered crawler of a host, a key, a source path or a URL."""
    if source.startswith(("http://", "https://")):
        return get_crawler_by_url(source)
    cls = get_crawler_by_url(f"https://{source.strip('/')}/")
    if cls is not None:
        return cls
    wanted = normalize_source(source)
    for candidate in load_sources():
        values = (
            getattr(candidate, "key", ""),
            getattr(candidate, "source_name", ""),
            _module_name(candidate),
        )
        if any(value and normalize_source(value) == wanted for value in values):
            return candidate
    return None


def _instantiate(cls: type[Crawler], url: str | None = None) -> Crawler:
    """A crawler ready to fetch, with `novel_url` set when it is already known.

    Uses `lncrawl.core.sources.prepare_crawler` (the downloader's own instantiation:
    set URL, `initialize`, log in) whenever it can produce an instance of `cls` for the
    URL. It cannot for a class loaded from a file that the registry does not know (or a
    test fake), and `prepare_crawler` needs a URL — both cases keep the manual
    instantiate/initialize/login below as the fallback for exactly those.
    """
    if url:
        try:
            prepared = prepare_crawler(url)
        except Exception:  # noqa: BLE001 -- fall back to manual instantiation below
            prepared = None
        if prepared is not None and isinstance(prepared, cls):
            return prepared
        if prepared is not None:
            try:
                prepared.close()
            except Exception:  # noqa: BLE001, S110 -- close failure is irrelevant here
                pass
    crawler = cls()
    if url:
        crawler.novel_url = url
        crawler.home_url = "{0.scheme}://{0.hostname}/".format(urlparse(url))
    crawler.initialize()
    if getattr(crawler, "login_required", False):
        username, password = crawler.get_credentials()
        if username:
            crawler.login(username, password)
    return crawler


def _results(call: Callable[[], Any]) -> list[Any] | None:
    """The list a listing method returns, or None when the source does not implement it."""
    try:
        return list(call() or [])
    except NotImplementedError:
        return None


def _first_url(results: Iterable[Any] | None) -> str | None:
    for result in results or []:
        url = (
            result.get("url")
            if isinstance(result, dict)
            else getattr(result, "url", None)
        )
        if url:
            return cast(str, url)
    return None


@dataclass
class LiveCrawl:
    """What one live run collected: the record, its sample bodies and the live-only evidence."""

    record: Record
    bodies: Bodies
    search_results: list[Any] | None = None
    browse_results: list[Any] | None = None
    cover: Cover | None = None
    crawler: Crawler | None = None


def run_live(
    source: str,
    *,
    url: str | None = None,
    query: str | None = None,
    name: str | None = None,
    job_deadline: int | None = None,
) -> LiveCrawl:
    """One novel of one source, read live: the record plus the samples asked for.

    ``job_deadline`` overrides the crawler's class ``job_deadline`` (21600 s,
    0 disables it) on the instance created here; None keeps the class default.
    The sweep passes 0: a queued verify job has no deadline.
    """
    if url is None and source.startswith(("http://", "https://")):
        # `verify https://site/novel/x --live`: the novel URL is the source spec.
        url = source
    try:
        cls = build_crawler_class(source, name)
        crawler = _instantiate(cls, url)
        if job_deadline is not None:
            crawler.job_deadline = job_deadline
    except VerifyError:
        raise
    except Exception as error:
        # A live run that cannot reach the site (or load its crawler) was not made:
        # exit 2, never a traceback that exits 1 like a failed check.
        raise VerifyError(f"{type(error).__name__}: {error}") from error
    try:
        search_results = (
            _results(lambda: crawler.search_novel(query)) if query else None
        )
        browse_results = _results(lambda: crawler.browse_novels(limit=BROWSE_LIMIT))
        target = url or _first_url(browse_results) or _first_url(search_results)
        if not target:
            raise VerifyError(
                "no novel URL to crawl: pass --url, or the source must list one "
                "(the search/browse checks found nothing either)"
            )
        if crawler.novel_url != target:
            crawler.novel_url = target
            crawler.home_url = "{0.scheme}://{0.hostname}/".format(urlparse(target))
        crawler.read_novel_info()
        format_novel(crawler)
        record = adapt_crawler(crawler)
        bodies = _live_bodies(crawler, record)
        cover = _download_cover(crawler, record.novel.cover_url)
        return LiveCrawl(
            record=record,
            bodies=bodies,
            search_results=search_results,
            browse_results=browse_results,
            cover=cover,
            crawler=crawler,
        )
    except VerifyError:
        raise
    except Exception as error:
        # Any crawler call failing (network, parse, adapter) means the run could not
        # be made — `_results` alone swallowing live failures would exit 1 via a
        # traceback, indistinguishable from "a check failed". Per-chapter body and
        # cover downloads are already contained inside `_live_bodies`/`_download_cover`
        # as scorecard evidence (n/a / FAIL), not run failures.
        raise VerifyError(f"{type(error).__name__}: {error}") from error
    finally:
        try:
            crawler.close()
        except Exception:  # noqa: BLE001, S110 -- a close failure must not hide the run or its error
            pass


def _live_bodies(crawler: Crawler, record: Record) -> Bodies:
    """The first, middle and last chapter body of a live crawl (the 3 samples)."""
    count = len(record.chapters)
    bodies = Bodies(chapters=count, sample_indexes=sample_indexes(count))
    if count != len(crawler.chapters):
        bodies.error = (
            f"the source listed {len(crawler.chapters)} chapters, the record {count}"
        )
    for index in sorted(bodies.sample_indexes):
        if index >= len(crawler.chapters):  # the counts differed, reported above
            continue
        body = ""
        try:
            body = crawler.download_chapter_body(crawler.chapters[index]) or ""
        except Exception as error:  # noqa: BLE001 -- one chapter must not lose the whole scorecard
            bodies.error = f"{type(error).__name__}: {error}"
        bodies.attempt(index, record.chapters[index], body)
    return bodies


def _download_cover(crawler: Crawler, url: str | None) -> Cover | None:
    """The novel cover as a `Cover` result: None when the record names none (live only)."""
    if not url:
        return None
    try:
        image = crawler.download_image(url)
    except Exception as error:  # noqa: BLE001 -- a cover download failure is scorecard evidence, not a run failure
        return Cover(url=url, error=f"{type(error).__name__}: {error}")
    return Cover(
        url=url,
        width=image.width,
        height=image.height,
        image_format=image.format or "",
    )
