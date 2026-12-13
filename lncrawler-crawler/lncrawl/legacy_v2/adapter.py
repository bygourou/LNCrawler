"""The v2 compatibility adapter: crawler objects → a v3 `Record`.

Every one of the ~700 sources still implements the v2 interface: it fills
`Crawler.novel_title`, `novel_author`, `novel_tags`, `volumes` and `chapters` (model objects
or plain dicts), and optionally `status`, `genres`/`tags`, `has_mtl`, `alternative_titles`,
`translators`, … The import reads a **record** (`lncrawl/core/record.py`), so this
module is the one place that turns the v2 shape into it. Its entry point is
`adapt_crawler(crawler, completed=False)` — a live source, after `read_novel_info` (and
after `download_chapters` when the bodies were fetched).

What it decides, and what it deliberately leaves alone:

- `key` comes from the default `chapter_key`, or from the source's own override when a
  crawler is adapted. A chapter with no URL has no key, and the schema rejects it: that is the
  bug surfacing here instead of every such chapter sharing one key.
- `number`/`number_source` come from the shared parser. A source that sets the number
  itself (`number_source = site`) does not exist in v2 — that is a v3 source, which does not
  use this adapter at all.
- `kind` defaults to `main`: a v2 source has a kind only when it set one itself, which
  keeps the catalogue's thresholds meaningful.
- genres and tags stay apart **when the source sets them** (`self.genres` / `self.tags`, 20
  sources today); otherwise the merged `novel_tags` list is all tags. This is what the v2
  `meta.json` already holds: `format_novel` merges genres and tags into `novel_tags`, so a
  tag list that is not repeated in `genres` loses nothing.
- `status` is mapped to the `NovelFromSource.STATUS_CHOICES` values, `Hiatus` → `On Hiatus`.
  A v2 crawler reports **one** status, about the text the site serves — which is a
  translation on a translation site, the bulk of the catalogue — so it goes to
  `translation_status` and `original_status` stays None (the site does not state the
  original work's status).
- `has_mtl` (a per-novel label the source reads: `readnovel_eu`, `truyenyy`,
  `baobeitranslation6`) → `translation_type = mtl`, and so does the merged disclosure regex
  matching the synopsis (the only other way to set it). A disclosure inside a chapter
  body is a flag, never a verdict (`mtl_flags`).
- `is_adult` → `age_rating = r18` when set (the DB's adult flag, `adult_from_source`).
- `edition` and `editors` are fields of the record itself, not keys in `extra`: the record
  schema is what the importer reads, so a field hidden in `extra` would never reach the DB.
- Dates are parsed with `lncrawl/core/dates.py`; `published_at` on a chapter, `release_date`
  on a volume and `year` on a novel are empty unless the source set them.
- `word_count`, `fingerprint` and `norm_length` are the downloader's (a chapter whose body
  was counted and hashed); the adapter copies them when the caller set them. `body_files` lets the
  caller pass the body file names the downloader resolved for this crawl, by position, so a
  record built from a copy of the novel names them too.

Django-free on purpose: the crawler validates the record before writing it, and the
API's `read_record` validates it again at import.
"""

import re
from collections.abc import Callable, Iterable
from typing import Any, Literal, cast

from lncrawl.core.dates import parse_date, parse_datetime, parse_year
from lncrawl.core.keys import chapter_key as default_chapter_key
from lncrawl.core.keys import source_key as key_of_url
from lncrawl.core.mtl_flags import DISCLOSURE_RE
from lncrawl.core.novel_info import novel_from_crawler
from lncrawl.core.numbering import KINDS, parse_title
from lncrawl.core.record import (
    ChapterRecord,
    CrawlRecord,
    NovelRecord,
    Record,
    VolumeRecord,
)
from lncrawl.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.models.base import Model

# The separators `format_novel` splits a tag list on, and the ones it splits alternative
# titles on (`novel_info.__format_tags`, `__split_values`).
_TAG_SEPARATORS = r"[,;/|\n]+"
_TITLE_SEPARATORS = r"[\n;]+"

# NovelStatus -> NovelFromSource.STATUS_CHOICES (lncrawler_api/models/sources_models.py).
# `Hiatus` is the only value that is not identical.
STATUS_VALUES = {
    NovelStatus.unknown: "Unknown",
    NovelStatus.ongoing: "Ongoing",
    NovelStatus.completed: "Completed",
    NovelStatus.hiatus: "On Hiatus",
    NovelStatus.cancelled: "Cancelled",
}


def status_value(status: NovelStatus | str | None) -> str | None:
    """The record's status value for a crawler's `NovelStatus`, or None when it says nothing."""
    if status is None:
        return None
    value: str = status.value if isinstance(status, NovelStatus) else str(status)
    if value in STATUS_VALUES.values():
        return value
    return STATUS_VALUES.get(
        cast(NovelStatus, getattr(NovelStatus, str(value).lower(), None))
    )


def chapter_key_for(crawler: object | None = None) -> Callable[[str], str]:
    """The key builder of a crawl: the source's own `chapter_key` override, else the default."""
    if crawler is not None:
        builder = getattr(crawler, "chapter_key", None)
        if builder is not None:
            return cast(Callable[[str], str], builder)
    return default_chapter_key


def adapt_crawler(
    crawler: Any, completed: bool = False, body_files: dict[int, str] | None = None
) -> Record:
    """A v3 `Record` for a live v2 crawl."""
    novel = novel_from_crawler(crawler)
    return record_from_novel(
        novel,
        source_key=getattr(crawler, "key", "") or key_of_url([crawler.novel_url]),
        chapter_key=chapter_key_for(crawler),
        completed=completed,
        rate_limited=bool(getattr(crawler, "rate_limited", False)),
        body_files=body_files,
    )


def record_from_novel(
    novel: Novel,
    *,
    source_key: str,
    chapter_key: Callable[[str], str] = default_chapter_key,
    completed: bool = False,
    rate_limited: bool = False,
    body_files: dict[int, str] | None = None,
) -> Record:
    """Build the record from a v2 `Novel` (the shape `save_metadata` writes).

    ``body_files`` is the downloader's resolution for this crawl, ``{position: body_file}``,
    and it wins when it names a file: that is the body this crawl wrote or reused,
    whatever the chapter object still says.
    """
    return Record(
        novel=novel_record(novel, source_key=source_key),
        volumes=[
            volume_record(volume) for volume in _models(novel.get("volumes"), Volume)
        ],
        chapters=[
            chapter_record(chapter, chapter_key, body_files=body_files)
            for chapter in _models(novel.get("chapters"), Chapter)
        ],
        crawl=CrawlRecord(rate_limited=rate_limited, completed=completed),
    )


def novel_record(novel: Novel, *, source_key: str) -> NovelRecord:
    """The novel half of the record: everything a v2 `Novel` states, nothing it does not."""
    genres, tags = _genres_and_tags(novel)
    status = status_value(novel.get("status"))
    return NovelRecord(
        title=str(novel.get("title") or ""),
        url=str(novel.get("url") or ""),
        authors=_values(novel.get("authors")),
        synopsis=novel.get("synopsis") or None,
        cover_url=novel.get("cover_url") or None,
        language=novel.get("language") or None,
        alternative_titles=_values(novel.get("alternative_titles"), _TITLE_SEPARATORS),
        source_key=source_key,
        genres=genres,
        tags=tags,
        work_type="unknown",
        translation_type=_translation_type(novel),
        original_language=None,
        original_status=None,
        translation_status=status,
        # : the record's `groups[]` is the existing `translators` M2M.
        groups=_values(novel.get("translators")),
        # Both are real fields of the record, not `extra` keys; the 100-char cap on the
        # edition is the DB column's own limit.
        editors=_values(novel.get("editors")),
        edition=str(novel.get("edition") or "").strip()[:100],
        year=parse_year(novel.get("year")),
        source_rating=None,
        source_views=None,
        age_rating="r18" if novel.get("is_adult") else None,
        novelupdates_url=novel.get("novelupdates_url") or None,
        original_publisher=novel.get("original_publisher") or None,
        english_publisher=novel.get("english_publisher") or None,
        source_version=int(novel.get("source_version") or 1),
    )


def volume_record(volume: Volume) -> VolumeRecord:
    """One volume: the id a chapter points at, its title and its cover."""
    return VolumeRecord(
        id=_positive_int(volume.get("id")),
        number=None,
        title=str(volume.get("title") or ""),
        cover_url=volume.get("cover_url") or None,
        synopsis=volume.get("synopsis") or None,
        release_date=parse_date(volume.get("release_date")),
        isbn=volume.get("isbn") or None,
    )


def chapter_record(
    chapter: Chapter,
    chapter_key: Callable[[str], str] = default_chapter_key,
    body_files: dict[int, str] | None = None,
) -> ChapterRecord:
    """One chapter: its key, its parsed number, its kind, and whatever the source set."""
    url = str(chapter.get("url") or "")
    title = str(chapter.get("title") or "")
    parsed = parse_title(title)
    kind = str(chapter.get("kind") or "")
    fingerprint = chapter.get("fingerprint")
    norm_length = chapter.get("norm_length")
    if fingerprint is None or norm_length is None:
        fingerprint = norm_length = None
    body_file = chapter.get("body_file") or None
    if body_files is not None:
        body_file = body_files.get(chapter.get("id")) or body_file
    return ChapterRecord(
        key=chapter_key(url),
        url=url,
        title=title,
        number=parsed.number,
        number_source=cast(Literal["none", "parsed", "site"], parsed.number_source),
        kind=cast(
            Literal["main", "side", "prologue", "epilogue", "illustration", "notice"],
            kind if kind in KINDS else "main",
        ),
        volume=_positive_int(chapter.get("volume")),
        number_in_volume=None,
        published_at=parse_datetime(chapter.get("published_at")),
        locked=bool(chapter.get("locked")),
        body_file=body_file,
        word_count=_count(chapter.get("word_count")),
        fingerprint=fingerprint,
        norm_length=norm_length,
    )


def _models[T: Model](items: Iterable[Any] | None, model: type[T]) -> list[T]:
    """Model objects for a list that may hold plain dicts (some sources append dicts)."""
    return [item if isinstance(item, model) else model(**item) for item in items or []]


def _values(value: object, separators: str | None = None) -> list[str]:
    """A str-or-list field as a de-duplicated list of non-empty strings.

    A string is split on ``separators`` first: a v2 `meta.json` holds one novel's tags as one
    comma-separated string (`novlove`), and `format_novel` splits the same way before the
    importer sees them, so the two agree.
    """
    if not value:
        return []
    parts: list[Any] = (
        [value] if isinstance(value, str) else list(cast(Iterable[Any], value))
    )
    if separators is not None:
        parts = [piece for part in parts for piece in re.split(separators, str(part))]
    result: list[str] = []
    for item in parts:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _genres_and_tags(novel: Novel) -> tuple[list[str], list[str]]:
    """The source's own split when it has one, else everything it listed as a tag.

    `format_novel` merges novel_tags + genres + tags into `novel_tags`, so a tag that is also
    a genre is in both lists. Keeping the source's tags and dropping the genres from them is
    the split the record asks for without losing anything the site showed.
    """
    genres = _values(novel.get("genres"), _TAG_SEPARATORS)
    tags = _values(novel.get("tags"), _TAG_SEPARATORS)
    if not genres and not tags:
        return [], _values(novel.get("novel_tags"), _TAG_SEPARATORS)
    merged = _values(novel.get("novel_tags"), _TAG_SEPARATORS)
    for tag in tags + merged:
        if tag not in genres and tag not in tags:
            tags.append(tag)
    return genres, tags


def _translation_type(novel: Novel) -> Literal["mtl", "unknown"]:
    """`mtl` from the site's own per-novel label, or from a disclosure in its synopsis."""
    if novel.get("has_mtl"):
        return "mtl"
    if DISCLOSURE_RE.search(str(novel.get("synopsis") or "")):
        return "mtl"
    return "unknown"


def _positive_int(value: object) -> int | None:
    """The id of a volume, or None: v2 writes 0 for "no volume"."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _count(value: object) -> int | None:
    """A non-negative word count, or None when the source/crawler did not count it."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
