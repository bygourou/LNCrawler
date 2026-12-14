"""Read-only import of a NovelUpdates reading-list XML export.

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
from collections import defaultdict
from typing import Any

from django.db import connection
from django.db.models import Q
from django.db.models.functions import Lower
from lxml import etree

from lncrawler_api.errors import DomainError
from lncrawler_api.models import AlternativeTitle, NovelFromSource
from lncrawler_api.models.novels_models import Novel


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
