"""Import of a NovelUpdates reading-list XML export: parse/match, then apply.

The export lives behind NovelUpdates > Reading List > Global Settings >
"Export Reading List" and looks like this::

    <nu_readinglist>
      <list>Reading (Manual)
        <series><title>D-Genesis</title><chp>v0c0</chp></series>
        ...
      </list>
    </nu_readinglist>

The list name is the direct text node of ``<list>``; each ``<series>`` holds a
``<title>`` and an optional ``<chp>`` (``vXcY``, ``cY``, ``Y`` or empty). The
file carries no URL or status, so entries are matched by title against the
local library.
"""

import re
import uuid
from collections import defaultdict
from typing import Any

from django.db import connection, transaction
from django.db.models import Max, Q
from django.db.models.functions import Lower
from lxml import etree

from auth_app.models import CustomUser
from lncrawler_api.errors import DomainError
from lncrawler_api.models import AlternativeTitle, NovelFromSource
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.sources_models import Chapter, Volume
from lncrawler_api.models.users_models import (
    LibraryFolder,
    NovelBookmark,
    ReadingHistory,
)
from lncrawler_api.services.reading_history import set_reading_position


class InvalidImport(DomainError):
    """The uploaded export cannot be used (empty, malformed, or not an NU export)."""

    code = "invalid_import"


MAX_UPLOAD_BYTES = 5 * 1024 * 1024

_CHP_RE = re.compile(r"^(?:v(\d+))?c(\d+)$")
_NUM_RE = re.compile(r"^(\d+)$")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]{4,}")


def _parser() -> etree.XMLParser:
    # Never resolve external entities and forbid network access: the upload is
    # untrusted. ``huge_tree`` off caps entity expansion (billion laughs).
    return etree.XMLParser(
        resolve_entities=False, no_network=True, huge_tree=False, recover=False
    )


def _safe_int(digits: str) -> int:
    # Progress ids are small; a huge digit string is bogus and int() would raise
    # on Python's digit limit, so treat it as unknown.
    return int(digits) if len(digits) <= 9 else 0


def parse_chp(raw: str | None) -> tuple[int, int]:
    """(volume, chapter) from an NU ``<chp>`` value; ``(0, 0)`` when unknown."""
    if not raw:
        return 0, 0
    value = raw.strip().lower()
    match = _CHP_RE.match(value)
    if match:
        return _safe_int(match.group(1) or "0"), _safe_int(match.group(2))
    match = _NUM_RE.match(value)
    if match:
        return 0, _safe_int(match.group(1))
    return 0, 0


def folder_name_for(list_name: str | None) -> str:
    """NU's list label as a library folder name ("Reading (Manual)" -> "Reading")."""
    name = (list_name or "").strip()
    return re.sub(r"\s*\((?:manual|auto)\)$", "", name, flags=re.IGNORECASE).strip()


def parse_nu_export(data: bytes) -> list[dict[str, Any]]:
    """Parse export bytes into ``[{list_name, title, volume, chapter}, ...]``.

    Raises ``InvalidImport`` with a user-facing message when the payload is too
    large, malformed, or not an NU reading-list export.
    """
    if not data:
        raise InvalidImport("The uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise InvalidImport("The uploaded file is too large (max 5 MB).")
    try:
        root = etree.fromstring(data, parser=_parser())
    except (etree.XMLSyntaxError, etree.ParserError) as exc:
        raise InvalidImport("This is not a valid XML file.") from exc

    if root is None or root.tag != "nu_readinglist":
        raise InvalidImport(
            "This does not look like a NovelUpdates reading-list export."
        )

    entries: list[dict[str, Any]] = []
    for list_el in root.findall("list"):
        list_name = (list_el.text or "").strip()
        for series in list_el.findall("series"):
            title = (series.findtext("title") or "").strip()
            if not title:
                continue
            volume, chapter = parse_chp(series.findtext("chp"))
            entries.append(
                {
                    "list_name": list_name,
                    "title": title,
                    "volume": volume,
                    "chapter": chapter,
                }
            )

    if not entries:
        raise InvalidImport("No series were found in this export.")
    return entries


def _title_query(value: str) -> Q:
    return Q(sources__title__icontains=value) | Q(
        sources__alternative_titles__name__icontains=value
    )


def _database_lowers(titles: list[str]) -> dict[str, str]:
    """Map each distinct title to ``lower(title)`` as Postgres computes it.

    The stored titles are lowered by Postgres (``Lower`` below), so the
    input titles must be lowered there too: Python's ``str.lower`` differs
    (Greek final sigma: ``'ΟΣ'.lower()`` is ``'ος'``, Postgres ``lower``
    gives ``'οσ'``; Turkish ``'İ'``: Python gives ``'i\u0307'``, Postgres
    ``'i'``), and either mismatch silently loses an exact hit that the old
    per-title ``__iexact`` query (both sides lowered by the database)
    found. One batched ``unnest`` query lowers every title at once.
    """
    unique = list(dict.fromkeys(titles))
    if not unique:
        return {}
    with connection.cursor() as cursor:
        cursor.execute("SELECT x, lower(x) FROM unnest(%s::text[]) AS x", [unique])
        return {str(title): str(lowered) for title, lowered in cursor.fetchall()}


def _exact_matches(titles: list[str]) -> dict[str, list[Novel]]:
    """Exact (case-insensitive) title hits for every title, in two grouped queries.

    Maps each title as given to its novels in id order (the order the
    per-title query returned), capped at the 5 the caller considers.
    """
    lowers_by_title = _database_lowers(titles)
    lowers = set(lowers_by_title.values())
    hits: dict[str, set[Any]] = defaultdict(set)
    for lower, novel_id in (
        NovelFromSource.objects.annotate(_lower=Lower("title"))
        .filter(_lower__in=lowers)
        .values_list("_lower", "novel_id")
    ):
        hits[str(lower)].add(novel_id)
    for lower, novel_id in (
        AlternativeTitle.objects.annotate(_lower=Lower("name"))
        .filter(_lower__in=lowers)
        .values_list("_lower", "novels__novel_id")
    ):
        if novel_id is not None:
            hits[str(lower)].add(novel_id)
    novels = Novel.objects.in_bulk([pk for ids in hits.values() for pk in ids])
    by_lower = {
        lower: [novels[pk] for pk in sorted(ids) if pk in novels][:5]
        for lower, ids in hits.items()
    }
    return {
        title: by_lower[lower]
        for title, lower in lowers_by_title.items()
        if lower in by_lower
    }


def _fuzzy_candidates(title: str) -> list[Novel]:
    """Up to 5 substring matches for a title with no exact hit."""
    candidates = list(
        Novel.objects.filter(_title_query(title)).distinct().order_by("id")[:5]
    )
    if not candidates:
        # Long titles like "... (LN)" rarely match verbatim; retry on the
        # longest significant token.
        tokens = _TOKEN_RE.findall(title)
        if tokens:
            token = max(tokens, key=len)
            candidates = list(
                Novel.objects.filter(_title_query(token)).distinct().order_by("id")[:5]
            )
    return candidates


def match_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate parsed entries with ``status``, ``novel`` and ``candidates``."""
    exact_by_title = _exact_matches([entry["title"] for entry in entries])
    for index, entry in enumerate(entries):
        entry["index"] = index
        exact = exact_by_title.get(entry["title"], [])
        if len(exact) == 1:
            novel, candidates = exact[0], []
        elif exact:
            # Several novels share the title: let the user disambiguate.
            novel, candidates = None, exact
        else:
            novel, candidates = None, _fuzzy_candidates(entry["title"])
        if novel is not None:
            entry["status"] = "matched"
        elif candidates:
            entry["status"] = "ambiguous"
        else:
            entry["status"] = "unmatched"
        entry["novel"] = novel
        entry["candidates"] = candidates
    return entries


def parse_import(data: bytes) -> list[dict[str, Any]]:
    """Parse export bytes and annotate each entry with its match outcome."""
    return match_entries(parse_nu_export(data))


def _resolve_chapter(novel: Novel, chapter_id: int, volume_id: int) -> Chapter | None:
    """Best-effort local Chapter for an NU progress marker, or ``None``."""
    if chapter_id > 0:
        chapter = (
            Chapter.objects.filter(
                novel_from_source__novel=novel, chapter_id=chapter_id
            )
            .order_by("novel_from_source_id")
            .first()
        )
        if chapter is not None:
            return chapter

    if volume_id > 0:
        target = (
            Volume.objects.filter(novel_from_source__novel=novel, volume_id=volume_id)
            .exclude(start_chapter__isnull=True)
            .order_by("novel_from_source_id")
            .values_list("start_chapter", flat=True)
            .first()
        )
        if target is None:
            target = (
                Chapter.objects.filter(novel_from_source__novel=novel, volume=volume_id)
                .order_by("chapter_id")
                .values_list("chapter_id", flat=True)
                .first()
            )
        if target is not None:
            return (
                Chapter.objects.filter(
                    novel_from_source__novel=novel, chapter_id=target
                )
                .order_by("novel_from_source_id")
                .first()
            )
    return None


def apply_novelupdates_import(
    user: CustomUser, entries: list[dict[str, Any]]
) -> dict[str, int]:
    """Create bookmarks/folders/progress from resolved entries, in one transaction.

    ``entries`` are validated dicts (``novel_id``/``folder``/``volume``/
    ``chapter`` keys). Returns the apply counters. Unknown novels are
    skipped; progress never moves backwards.
    """
    wanted_ids = {item["novel_id"] for item in entries}
    novels = {str(n.id): n for n in Novel.objects.filter(id__in=wanted_ids)}

    counters: dict[str, int] = {
        "bookmarked": 0,
        "already_bookmarked": 0,
        "skipped": 0,
        "progress_set": 0,
        "folders_created": 0,
    }

    with transaction.atomic():
        max_position = NovelBookmark.objects.filter(user=user).aggregate(
            max_position=Max("position")
        )["max_position"]
        # ponytail: position is read once then handed out; concurrent applies by
        # the same user can duplicate positions (ordering only). Lock if it matters.
        next_position = int(max_position + 1) if max_position is not None else 0

        # One read for every wanted folder, then one bulk INSERT for
        # the missing ones (ignore_conflicts keeps a concurrent
        # apply's folder authoritative; the re-read below picks it
        # up), instead of a get_or_create SELECT per entry.
        # Only folders of entries that will not be skipped: a skipped
        # (unknown) novel must not create its folder, as before.
        # First-appearance entry order, not sorted: every import
        # folder lands at position=0 and the library lists by
        # (position, created_at), so creation order is listing order
        # (folders were created as the entries were walked).
        wanted_folders = list(
            dict.fromkeys(
                item["folder"].strip()
                for item in entries
                if str(item["novel_id"]) in novels and item["folder"].strip()
            )
        )
        folders: dict[str, LibraryFolder] = {
            folder.name: folder
            for folder in LibraryFolder.objects.filter(
                user=user, name__in=wanted_folders
            )
        }
        missing_folders = [name for name in wanted_folders if name not in folders]
        if missing_folders:
            # bulk_create returns every input object even when
            # ignore_conflicts skips the insert (preset UUID pks), so
            # its return value says nothing about who won a race:
            # trust only a re-read, and count a re-read row as created
            # here only if its pk is one generated locally.
            new_folders = [
                LibraryFolder(id=uuid.uuid4(), user=user, name=name)
                for name in missing_folders
            ]
            generated_ids = {folder.pk for folder in new_folders}
            LibraryFolder.objects.bulk_create(new_folders, ignore_conflicts=True)
            reread = {
                folder.name: folder
                for folder in LibraryFolder.objects.filter(
                    user=user, name__in=missing_folders
                )
            }
            counters["folders_created"] += sum(
                folder.pk in generated_ids for folder in reread.values()
            )
            folders.update(reread)
        seen_bookmarks: set[Any] = set()
        for item in entries:
            novel = novels.get(str(item["novel_id"]))
            if novel is None:
                counters["skipped"] += 1
                continue

            folder = folders.get(item["folder"].strip())

            # A novel repeated in one payload reuses the first
            # entry's outcome: counts as already bookmarked, no
            # second get_or_create (its folder/progress handling
            # below still follows this entry, as before).
            if novel.pk in seen_bookmarks:
                created = False  # the counter block below counts it
            else:
                seen_bookmarks.add(novel.pk)
                _, created = NovelBookmark.objects.get_or_create(
                    user=user,
                    novel=novel,
                    defaults={"position": next_position, "folder": folder},
                )
            if created:
                next_position += 1
                counters["bookmarked"] += 1
            else:
                counters["already_bookmarked"] += 1

            chapter_id = item["chapter"]
            volume_id = item["volume"]
            if chapter_id or volume_id:
                chapter = _resolve_chapter(novel, chapter_id, volume_id)
                if chapter is not None:
                    # Best-effort: never move a user's progress backwards. Only a row that changed counts.
                    before = (
                        ReadingHistory.objects.filter(user=user, novel=novel)
                        .values_list("current_chapter_id", "position")
                        .first()
                    )
                    row = set_reading_position(
                        user,
                        novel,
                        chapter.novel_from_source,
                        chapter,
                        1,
                        forward_only=True,
                    )
                    if (row.current_chapter_id, row.position) != before:
                        counters["progress_set"] += 1
    return counters
