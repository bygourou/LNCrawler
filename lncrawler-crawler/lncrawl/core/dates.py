"""Site dates as ``date``/``datetime``.

Some sources print a release date, a publication date or a year in their own format. The
record wants a real ``date``/an aware ``datetime`` (`NovelRecord.year`,
`ChapterRecord.published_at`, `VolumeRecord.release_date`), so the conversion happens here
once instead of in each source's first attempt. A value that cannot be read unambiguously is
None — the same rule the number parser follows: a wrong date is worse than none.

Only unambiguous shapes are accepted:

- ISO 8601: ``2023-05-01``, ``2023-05-01T10:30:00``, ``2023-05-01T10:30:00Z``,
  ``2023-05-01T10:30:00+02:00``;
- a month by name: ``May 1, 2023``, ``1 May 2023``, ``May 1 2023``;
- the CJK shape: ``2023年5月1日``.

``01/05/2023`` is deliberately not parsed: day-first and month-first sites write the same
string, and guessing wrong moves a date by months (the source knows its format — it can pass
an ISO string, or parse it itself and hand over a ``date``).
"""

import re
from datetime import UTC, date, datetime

# A bare ISO date, or an ISO datetime whose offset may be missing.
_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_MONTH_FIRST_RE = re.compile(
    r"^(?P<month>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4})$"
)
_DAY_FIRST_RE = re.compile(
    r"^(?P<day>\d{1,2})\s+(?P<month>[A-Za-z]{3,9})\.?,?\s+(?P<year>\d{4})$"
)
_CJK_RE = re.compile(
    r"^(?P<year>\d{4})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日?$"
)
_MONTHS = {
    name: index
    for index, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}


def _named(match: re.Match[str]) -> date | None:
    """The ``date`` of a month-by-name match, or None when the month is not a month."""
    month = _MONTHS.get(match.group("month").lower())
    if month is None:
        return None
    return _safe_date(int(match.group("year")), month, int(match.group("day")))


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date(value: str | date | datetime | None) -> date | None:
    """A ``date`` from a site string (or an existing date/datetime), else None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    if _ISO_RE.match(text):
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return None
    match = _CJK_RE.match(text)
    if match:
        return _safe_date(
            int(match.group("year")), int(match.group("month")), int(match.group("day"))
        )
    for pattern in (_MONTH_FIRST_RE, _DAY_FIRST_RE):
        match = pattern.match(text)
        if match:
            return _named(match)
    return None


def parse_datetime(value: str | date | datetime | None) -> datetime | None:
    """An **aware** ``datetime`` from a site string, else None.

    A value with no offset is read as UTC rather than as local time: the server's timezone is
    not the site's, and the record requires an aware value (`AwareDatetime`).
    """
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    text = str(value or "").strip()
    if not text:
        return None
    if _ISO_RE.match(text):
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    day = parse_date(text)
    if day is None:
        return None
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def parse_year(value: str | int | None) -> int | None:
    """A four-digit year from a site string or a number, else None."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 1 <= value <= 9999 else None
    match = re.search(r"\b(\d{4})\b", str(value or ""))
    return int(match.group(1)) if match else None


if __name__ == "__main__":
    # Run from lncrawler-crawler/: python -m lncrawl.core.dates
    assert parse_date("2023-05-01") == date(2023, 5, 1)  # noqa: S101 -- module self-check, run as python -m <module>
    assert parse_date("May 1, 2023") == date(2023, 5, 1)  # noqa: S101 -- module self-check, run as python -m <module>
    assert parse_date("1 May 2023") == date(2023, 5, 1)  # noqa: S101 -- module self-check, run as python -m <module>
    assert parse_date("2023年5月1日") == date(2023, 5, 1)  # noqa: S101 -- module self-check, run as python -m <module>
    assert parse_date("01/05/2023") is None  # noqa: S101 -- module self-check, run as python -m <module>
    assert parse_date("soon") is None  # noqa: S101 -- module self-check, run as python -m <module>
    _dt = parse_datetime("2023-05-01T10:30:00Z")
    assert _dt is not None and _dt.tzinfo is not None  # noqa: S101 -- module self-check, run as python -m <module>
    _dt2 = parse_datetime("2023-05-01")
    assert _dt2 is not None and _dt2.hour == 0  # noqa: S101 -- module self-check, run as python -m <module>
    print("self-check OK")  # noqa: T201 -- self-check output
