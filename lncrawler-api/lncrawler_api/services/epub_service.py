"""
EPUB generation for a novel source.

Builds an EPUB directly with the stdlib zipfile module (no external ebook
dependency). Chapters are streamed one by one into the archive so memory stays
flat even for novels with thousands of chapters. Only the images actually
referenced by the selected chapters are copied in.

Generated books are cached inside the source folder (`epub_cache/`) and reused
until the source is updated (`last_chapter_update`) or the cache TTL expires.
"""

import fcntl
import html
import logging
import mimetypes
import os
import re
import tempfile
import zipfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from auth_app.models import CustomUser
from lncrawler_api.languages import RTL_LANGUAGES
from lncrawler_api.models import Chapter, Job, NovelFromSource
from lncrawler_api.services import job_lease
from lncrawler_api.utils.chapter_access import body_path, display_number
from lncrawler_api.utils.chapter_label import format_chapter_label
from lncrawler_api.utils.chapter_utils import SourceLockTimeout, iter_source_chapters
from lncrawler_api.utils.folders import make_subfolders

logger = logging.getLogger("lncrawler_api")

CACHE_DIRNAME = "epub_cache"
LOCK_SUFFIX = ".lock"
# How many chapters between progress callbacks while building.
PROGRESS_EVERY = 100
MAX_CACHE_AGE = timedelta(hours=settings.EPUB_CACHE_HOURS)

_LEADING_HEADING_RE = re.compile(r"^\s*<h[1-6][\s>]", re.IGNORECASE)
STYLESHEET = (
    "body{line-height:1.5;margin:1em;overflow-wrap:break-word}"
    "h1,h2,h3{line-height:1.25;page-break-after:avoid;break-after:avoid}"
    "h1{font-size:1.4em;margin:1em 0}"
    "p{margin:0 0 .8em}"
    "img{max-width:100%;height:auto}"
    "blockquote{margin:1em 1.5em}"
    "hr{margin:1.5em 0}"
    ".cover{margin:0;padding:0;text-align:center}"
    ".cover img{max-width:100%;max-height:100%}"
    ".titlepage{text-align:center}"
    ".titlepage .author{font-style:italic;margin-bottom:2em}"
    ".titlepage .synopsis{text-align:start}"
    '[dir="rtl"]{direction:rtl;text-align:right}'
)

_IMG_SRC_RE = re.compile(r'(<img[^>]+src=["\'])([^"\']+)(["\'])', re.IGNORECASE)


def _source_root(source: NovelFromSource) -> str:
    """The source folder, which must exist: an epub is only built for a downloaded source."""
    root = source.absolute_source_path
    if root is None:
        raise ValueError(f"source {source.pk} has no folder on disk")
    return root


def _cache_dir(source: NovelFromSource) -> str:
    return os.path.join(_source_root(source), CACHE_DIRNAME)


def _book_filename(source: NovelFromSource, volume: int | None) -> str:
    parts = [source.novel.slug, source.source_slug or source.source_url]
    if volume is not None:
        parts.append(f"v{volume}")
    safe = "_".join(re.sub(r"[^A-Za-z0-9._-]", "-", p) for p in parts)
    return f"{safe}.epub"


def _cached_book_path(source: NovelFromSource, volume: int | None) -> str:
    return os.path.join(_cache_dir(source), _book_filename(source, volume))


def _is_cache_fresh(path: str, source: NovelFromSource) -> bool:
    if not os.path.exists(path):
        return False
    if (
        timezone.now()
        - datetime.fromtimestamp(
            os.path.getmtime(path), tz=timezone.get_current_timezone()
        )
        > MAX_CACHE_AGE
    ):
        return False
    if source.last_chapter_update:
        return os.path.getmtime(path) >= source.last_chapter_update.timestamp()
    return True


def _chapter_queryset(source: NovelFromSource, volume: int | None) -> QuerySet[Chapter]:
    qs = (
        source.chapters.filter(has_content=True)  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        # Every column the build reads: the label needs `number` and the body read
        # needs `body_ref`, so a deferred one would be a query per chapter.
        .only(
            "chapter_id",
            "title",
            "images",
            "volume",
            "volume_title",
            "number",
            "body_ref",
        )
        .order_by("chapter_id")
    )
    if volume is not None:
        qs = qs.filter(volume=volume)
    return qs


def _select_chapters(source: NovelFromSource, volume: int | None) -> list[Chapter]:
    return list(_chapter_queryset(source, volume))


def has_downloadable_chapters(
    source: NovelFromSource, volume: int | None = None
) -> bool:
    return _chapter_queryset(source, volume).exists()


def cached_epub(
    source: NovelFromSource, volume: int | None = None
) -> tuple[str, str] | None:
    """Return (path, filename) when a fresh cached epub exists, else None."""
    dest = _cached_book_path(source, volume)
    if _is_cache_fresh(dest, source):
        return dest, os.path.basename(dest)
    return None


def _absolute_cover(source: NovelFromSource) -> str | None:
    for rel in (source.cover_path, source.overview_picture_path, source.cover_min_path):
        if rel:
            candidate = os.path.join(settings.LNCRAWL_OUTPUT_PATH, rel)
            if os.path.isfile(candidate):
                return candidate
    return None


def _escape(text: str | None) -> str:
    return html.escape(text or "")


_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


class _XHTMLFragment(HTMLParser):
    """Rebuild crawled HTML as a well-formed XML fragment.

    Unclosed/mismatched tags are closed, void elements are self-closed, and
    text/attribute data is XML-escaped, so the result parses as XHTML.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []

    @staticmethod
    def _tag(tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> str:
        rendered = "".join(
            f' {name}="{html.escape(value or "", quote=True)}"' for name, value in attrs
        )
        return f"<{tag}{rendered}{' /' if self_closing else ''}>"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(self._tag(tag, attrs, tag in _VOID_TAGS))
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(self._tag(tag, attrs, True))

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_TAGS or tag not in self.stack:
            return
        while self.stack:
            open_tag = self.stack.pop()
            self.parts.append(f"</{open_tag}>")
            if open_tag == tag:
                break

    def handle_data(self, data: str) -> None:
        self.parts.append(html.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        safe = data.replace("--", "- -")
        self.parts.append(f"<!--{safe}-->")

    def close(self) -> None:
        super().close()
        while self.stack:
            self.parts.append(f"</{self.stack.pop()}>")


def _to_xhtml(fragment: str | None) -> str:
    """Escape stray ampersands and repair an HTML fragment into well-formed XML."""
    fragment = _AMP_RE.sub("&amp;", fragment or "")
    parser = _XHTMLFragment()
    parser.feed(fragment)
    parser.close()
    return "".join(parser.parts)


def _is_rtl(source: NovelFromSource) -> bool:
    return (source.language or "en").split("-")[0].lower() in RTL_LANGUAGES


def _html_open(source: NovelFromSource, extra: str = "") -> str:
    lang = _escape(source.language or "en")
    direction = ' dir="rtl"' if _is_rtl(source) else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'
        f' lang="{lang}" xml:lang="{lang}"{direction}{extra}>'
    )


def _chapter_title(chapter: Chapter, language: Any = "en") -> str:
    labelled = format_chapter_label(chapter.title, display_number(chapter), language)
    return labelled


def _image_media_type(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "image/jpeg"


def _rewrite_images(body: str | None, image_dir: str) -> tuple[str, list[str]]:
    """Point local image srcs at the epub's images folder.

    A src is local when its basename exists in the source's image folder; remote
    URLs and unknown files are left untouched. Returns (body, copied names).
    """
    copied: list[str] = []

    def repl(match: re.Match[str]) -> str:
        src = match.group(2)
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|//)", src, re.IGNORECASE):
            return match.group(0)
        name = src.split("#", 1)[0].split("?", 1)[0].rsplit("/", 1)[-1]
        if name and os.path.isfile(os.path.join(image_dir, name)):
            copied.append(name)
            return f"{match.group(1)}../images/{name}{match.group(3)}"
        return match.group(0)

    return _IMG_SRC_RE.sub(repl, body or ""), copied


def _write_chapter(
    zf: zipfile.ZipFile,
    chapter: Chapter,
    source: NovelFromSource,
    image_dir: str,
    seen_images: set[str],
    data: dict[str, Any] | None,
) -> None:
    data = data or {}
    body = data.get("body") or ""
    body, copied = _rewrite_images(body, image_dir)

    for name in copied:
        if name in seen_images:
            continue
        path = os.path.join(image_dir, name)
        if os.path.exists(path):
            zf.write(path, f"OEBPS/images/{name}")
            seen_images.add(name)
    title = _escape(_chapter_title(chapter, source.language))
    # Bodies carry no title of their own: add one so every chapter has a heading.
    heading = "" if _LEADING_HEADING_RE.match(body) else f"<h1>{title}</h1>"
    doc = (
        _html_open(source) + f"<head><title>{title}</title>"
        '<meta charset="utf-8"/>'
        '<link rel="stylesheet" type="text/css" href="../style.css"/></head>'
        f'<body epub:type="bodymatter chapter">{heading}{_to_xhtml(body)}</body></html>'
    )
    zf.writestr(f"OEBPS/text/chapter_{chapter.chapter_id:05}.xhtml", doc)


def _write_cover_page(
    zf: zipfile.ZipFile, source: NovelFromSource, cover_name: str
) -> None:
    title = _escape(source.title)
    doc = (
        _html_open(source) + f'<head><title>{title}</title><meta charset="utf-8"/>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>'
        f'<body class="cover"><section epub:type="cover"><img src="images/{cover_name}" alt="{title}"/></section></body></html>'
    )
    zf.writestr("OEBPS/cover.xhtml", doc)


def _authors(source: NovelFromSource) -> list[str]:
    return [a.name for a in source.authors.all()]


def _write_title_page(zf: zipfile.ZipFile, source: NovelFromSource, title: str) -> None:
    authors = ", ".join(_authors(source))
    synopsis = "".join(
        f"<p>{_escape(line.strip())}</p>"
        for line in (source.synopsis or "").splitlines()
        if line.strip()
    )
    doc = (
        _html_open(source)
        + f'<head><title>{_escape(title)}</title><meta charset="utf-8"/>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>'
        '<body class="titlepage"><section epub:type="titlepage">'
        f"<h1>{_escape(title)}</h1>"
        + (f'<p class="author">{_escape(authors)}</p>' if authors else "")
        + (f'<div class="synopsis">{synopsis}</div>' if synopsis else "")
        + "</section></body></html>"
    )
    zf.writestr("OEBPS/titlepage.xhtml", doc)


def _write_container_opf(
    zf: zipfile.ZipFile,
    source: NovelFromSource,
    chapters: list[Chapter],
    cover_name: str | None,
    image_names: list[str],
    series: tuple[str, int] | None = None,
) -> None:
    series_title, series_index = series or (None, None)
    title = _escape(source.title)
    if series:
        title = _escape(f"{series_title} \u2014 Part {series_index}")
    authors = _authors(source) or ["Unknown"]
    language = source.language or "en"
    uid = f"lncrawler-{source.id}"

    manifest: list[str] = [
        '<item id="style" href="style.css" media-type="text/css"/>',
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
    ]
    manifest.append(
        '<item id="titlepage" href="titlepage.xhtml" media-type="application/xhtml+xml"/>'
    )
    spine: list[str] = []
    cover_meta = ""
    if cover_name:
        manifest.append(
            f'<item id="cover-image" href="images/{cover_name}" '
            f'media-type="{_image_media_type(cover_name)}" properties="cover-image"/>'
        )
        manifest.append(
            '<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>'
        )
        spine.append('<itemref idref="cover"/>')
        cover_meta = '<meta name="cover" content="cover-image"/>'
    spine.append('<itemref idref="titlepage"/>')
    for i, name in enumerate(image_names):
        manifest.append(
            f'<item id="img_{i}" href="images/{html.escape(name, quote=True)}" '
            f'media-type="{_image_media_type(name)}"/>'
        )
    for ch in chapters:
        item_id = f"chapter_{ch.chapter_id:05}"
        manifest.append(
            f'<item id="{item_id}" href="text/{item_id}.xhtml" media-type="application/xhtml+xml"/>'
        )
        spine.append(f'<itemref idref="{item_id}"/>')

    series_meta = ""
    if series:
        series_meta = (
            '<meta property="belongs-to-collection" id="series">'
            f"{_escape(series_title)}</meta>"
            '<meta refines="#series" property="collection-type">series</meta>'
            f'<meta refines="#series" property="group-position">{series_index}</meta>'
            f'<meta name="calibre:series" content="{_escape(series_title)}"/>'
            f'<meta name="calibre:series_index" content="{series_index}"/>'
        )
    optional = ""
    if source.synopsis:
        optional += (
            f"<dc:description>{_escape(source.synopsis.strip())}</dc:description>"
        )
    for tag in source.tags.all():
        optional += f"<dc:subject>{_escape(tag.name)}</dc:subject>"
    publisher = source.english_publisher or source.original_publisher
    if publisher:
        optional += f"<dc:publisher>{_escape(publisher)}</dc:publisher>"
    for translator in source.translators.all():
        optional += f"<dc:contributor>{_escape(translator.name)}</dc:contributor>"
    if source.last_chapter_update:
        optional += (
            f"<dc:date>{source.last_chapter_update.strftime('%Y-%m-%d')}</dc:date>"
        )
    creators = "".join(f"<dc:creator>{_escape(a)}</dc:creator>" for a in authors)
    modified = timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="bookid">{uid}</dc:identifier>'
        f"<dc:title>{title}</dc:title>"
        f"{creators}"
        f"<dc:language>{_escape(language)}</dc:language>"
        f"{optional}"
        f'<meta property="dcterms:modified">{modified}</meta>'
        f"{cover_meta}{series_meta}"
        "</metadata>"
        f"<manifest>{''.join(manifest)}</manifest>"
        f'<spine page-progression-direction="{"rtl" if _is_rtl(source) else "ltr"}">'
        f"{''.join(spine)}</spine>"
        "</package>"
    )
    zf.writestr("OEBPS/content.opf", opf)


def _toc_items(chapters: list[Chapter], language: str | None) -> str:
    """Chapter list items, grouped under volume headings when volumes differ."""

    def link(c: Chapter) -> str:
        return (
            f'<li><a href="text/chapter_{c.chapter_id:05}.xhtml">'
            f"{_escape(_chapter_title(c, language))}</a></li>"
        )

    volumes = {c.volume for c in chapters}
    if len(volumes) <= 1:
        return "".join(link(c) for c in chapters)

    out: list[str] = []
    current: Any = object()
    group: list[Chapter] = []

    def flush() -> None:
        if group:
            first = group[0]
            label = first.volume_title or f"Volume {first.volume}"
            out.append(
                f'<li><a href="text/chapter_{first.chapter_id:05}.xhtml">{_escape(label)}</a>'
                f"<ol>{''.join(link(c) for c in group)}</ol></li>"
            )

    for c in chapters:
        if c.volume != current:
            flush()
            current, group = c.volume, []
        group.append(c)
    flush()
    return "".join(out)


def _write_nav(
    zf: zipfile.ZipFile,
    source: NovelFromSource,
    chapters: list[Chapter],
    has_cover: bool,
) -> None:
    landmarks: list[str] = []
    if has_cover:
        landmarks.append('<li><a epub:type="cover" href="cover.xhtml">Cover</a></li>')
    landmarks.append(
        '<li><a epub:type="titlepage" href="titlepage.xhtml">Title page</a></li>'
    )
    if chapters:
        landmarks.append(
            f'<li><a epub:type="bodymatter" href="text/chapter_{chapters[0].chapter_id:05}.xhtml">'
            "Start of text</a></li>"
        )
    nav = (
        _html_open(source)
        + '<head><title>Contents</title><meta charset="utf-8"/></head>'
        '<body><nav epub:type="toc" id="toc"><h1>Contents</h1>'
        f"<ol>{_toc_items(chapters, source.language)}</ol></nav>"
        f'<nav epub:type="landmarks" id="landmarks" hidden="hidden"><h1>Guide</h1><ol>{"".join(landmarks)}</ol></nav>'
        "</body></html>"
    )
    zf.writestr("OEBPS/nav.xhtml", nav)


def _build(
    source: NovelFromSource,
    chapters: list[Chapter],
    volume: int | None,
    dest: str,
    progress: Callable[[int, int], None] | None = None,
    series: tuple[str, int] | None = None,
) -> None:
    image_dir = os.path.join(_source_root(source), "images")
    cover_path = _absolute_cover(source)
    cover_name: str | None = None
    seen_images: set[str] = set()

    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                '<rootfiles><rootfile full-path="OEBPS/content.opf" '
                'media-type="application/oebps-package+xml"/></rootfiles></container>',
            )
            zf.writestr("OEBPS/style.css", STYLESHEET)
            if cover_path:
                # Fixed name so a chapter image can't collide with the cover.
                cover_name = "cover" + (
                    os.path.splitext(cover_path)[1].lower() or ".jpg"
                )
                zf.write(cover_path, f"OEBPS/images/{cover_name}")
                _write_cover_page(zf, source, cover_name)
                seen_images.add(cover_name)

            # Every body the epub may use is read in one streamed pass over the archive;
            # a failed read raises here, so no partial epub is written (the temp file is
            # removed below). Only the bodies this epub contains are parsed and kept, and
            # they are asked for by name: a v3 body is not named after its position.
            bodies: dict[str, Any] = dict(
                iter_source_chapters(
                    source.absolute_source_path,
                    wanted_names={body_path(chapter) for chapter in chapters},
                )
            )

            total = len(chapters)
            if progress:
                progress(0, total)
            for done, ch in enumerate(chapters, 1):
                _write_chapter(
                    zf, ch, source, image_dir, seen_images, bodies.get(body_path(ch))
                )
                if progress and done % PROGRESS_EVERY == 0 and done != total:
                    progress(done, total)
            if progress:
                progress(total, total)

            _write_container_opf(
                zf,
                source,
                chapters,
                cover_name,
                sorted(seen_images - ({cover_name} if cover_name else set())),
                series=series,
            )
            _write_title_page(zf, source, source.title)
            _write_nav(zf, source, chapters, bool(cover_name))
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


@contextmanager
def _build_lock(dest: str) -> Generator[None]:
    """Exclusive per-file lock so concurrent requests build one epub once.

    Mirrors ``source_lock``: if the lock file cannot be opened we log and
    proceed unlocked rather than fail the request.
    """
    lock_path = dest + LOCK_SUFFIX
    # A missing folder is not a lock failure: it raises here instead of being swallowed below.
    if not os.path.isdir(os.path.dirname(lock_path)):
        raise FileNotFoundError(
            f"Cache folder is missing: {os.path.dirname(lock_path)}"
        )
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as e:
        logger.warning("Could not open epub lock %s: %s", lock_path, e)
        yield
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def get_or_build_epub(
    source: NovelFromSource,
    volume: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[str, str]:
    """Return (path, filename) of a cached or freshly built epub for the source.

    `volume` of None means the full novel; otherwise only that volume.
    `progress(done, total)` is called periodically while a build runs.
    """
    dest = _cached_book_path(source, volume)
    if _is_cache_fresh(dest, source):
        return dest, os.path.basename(dest)

    # The cache folder is the only folder created here; the source folder must exist.
    make_subfolders(_source_root(source), CACHE_DIRNAME)
    with _build_lock(dest):
        # Another worker may have finished the same build while we waited.
        if _is_cache_fresh(dest, source):
            return dest, os.path.basename(dest)

        # Taken before reading chapters: the book is stamped with this time so a
        # chapter added while it builds still marks it stale.
        build_started = timezone.now().timestamp()
        chapters = _select_chapters(source, volume)
        if not chapters:
            raise ValueError("No downloadable chapters found for this selection.")

        logger.info(
            "Building epub for source=%s volume=%s chapters=%s",
            source.id,
            volume if volume is not None else "full",
            len(chapters),
        )
        _build(source, chapters, volume, dest, progress=progress)
        os.utime(dest, (build_started, build_started))
    return dest, os.path.basename(dest)


def epub_job_key(source_id: int, volume: int | None = None) -> str:
    """Job.query value identifying one epub build: epub:<source_id>:<volume|full>."""
    return f"epub:{source_id}:{'full' if volume is None else volume}"


def parse_epub_job_key(key: str) -> tuple[int, int | None]:
    """Inverse of epub_job_key. Returns (source_id, volume or None)."""
    parts = str(key or "").split(":")
    if len(parts) != 3 or parts[0] != "epub":
        raise ValueError(f"Invalid epub job key: {key!r}")
    source_id = int(parts[1])
    volume = None if parts[2] == "full" else int(parts[2])
    return source_id, volume


def active_job(job_type: str, key: str) -> Job | None:
    """The queued or running job of this type and key, or None."""
    from lncrawler_api.models import Job

    return Job.objects.filter(
        job_type=job_type,
        query=key,
        status__in=[Job.STATUS_CREATED, Job.STATUS_DOWNLOADING],
    ).first()


def enqueue_job(job_type: str, key: str, user: CustomUser | None = None) -> Job:
    """Return the active job of this type and key, creating one if none is running."""
    from lncrawler_api.models import Job

    existing = active_job(job_type, key)
    if existing is not None:
        return existing
    try:
        with transaction.atomic():
            return Job.objects.create(
                job_type=job_type,
                status=Job.STATUS_CREATED,
                query=key,
                user=user,
                progress_unit="chapters",
            )
    except IntegrityError:
        # A concurrent request created the active job first; the partial
        # unique constraint rejected ours. If that job has already finished,
        # reuse the most recent job of this key instead.
        existing = (
            active_job(job_type, key)
            or Job.objects.filter(
                job_type=job_type,
                query=key,
            )
            .order_by("-created_at")
            .first()
        )
        if existing is None:
            raise
        return existing


def enqueue_epub_job(
    source: NovelFromSource, volume: int | None = None, user: CustomUser | None = None
) -> Job:
    """Return the active job for this epub, creating one if none is running."""
    from lncrawler_api.models import Job

    return enqueue_job(Job.JOB_TYPE_EPUB, epub_job_key(source.id, volume), user=user)


def run_epub_job(job_id: UUID | str, payload: str) -> None:
    """Supervisor entry point: build the epub described by payload's job key."""
    from lncrawler_api.models import Job, NovelFromSource

    # Fenced on the claim's attempt: a lease-reclaimed zombie must not write this row.
    job = job_lease.load_or_none(job_id)
    if job is None:
        logger.error("EPUB job %s not found", job_id)
        return
    try:
        source_id, volume = parse_epub_job_key(payload)
        source = NovelFromSource.objects.select_related("novel").get(id=source_id)
        job.update_status(Job.STATUS_DOWNLOADING)
        path, filename = get_or_build_epub(
            source,
            volume,
            progress=lambda done, total: job.update_progress(done, total, "chapters"),
        )
        job.update_download_results(path, [filename])
        job.update_status(Job.STATUS_DOWNLOAD_COMPLETED)
    except SourceLockTimeout:
        # A crawl compressing this source owns the lock: a transient wait is not a
        # deterministic failure, so let the supervisor retry the job instead.
        raise
    except Exception as e:
        # Deterministic failures (no chapters, bad key, missing source) are
        # recorded on the job rather than re-raised, so the supervisor does not
        # retry them forever.
        logger.warning("EPUB job %s failed: %s", job_id, e, exc_info=True)
        job.update_status(Job.STATUS_FAILED, str(e) or "EPUB build failed")
