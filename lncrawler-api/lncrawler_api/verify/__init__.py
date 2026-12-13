"""`verify <source>`: the pass/fail scorecard of one source.

The command replaces two tools: the former smoke test and `qc_source.py`'s dump
read by a human. Review is reading the scorecard, nothing else. Every check is reported on
every run. Only the gate checks (`GATE_CHECKS` in `.checks`) decide pass/fail: the
other twelve are informational — measured and reported as `info`, never failing the run —
and the MTL flags are shown for the per-site decision, informational like the rest.

Two modes:

- **offline** (default): the record read from disk — `<source>` is a `meta.json`, the novel
  folder holding it, or a source name found in the library. The bodies are the record's own,
  read in one streamed pass through `iter_source_chapters` (loose `json/` files, then
  one `7z x -so`; never one decompression per chapter).
- **`--live`**: `<source>` is a source file, a source key or a novel URL. One novel page is
  fetched and its first, middle and last chapter body, the cover, and one `search`/`browse`
  page. The record is the crawler's own, through the v2 adapter (`lncrawl/legacy_v2`), so a
  source that is still on the v2 interface verifies exactly like it crawls.

What a record is: `read_record`'s v3 record (`lncrawl/core/record.py`). Offline records are
v3-only: a v2 `meta.json` (no `record_version`) is refused with the
clear `UnsupportedRecordVersion` error and scores as one failing `record` check. Only a live
record is adapter-produced, because every crawl still routes through it.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lncrawler_api.services.record import UnsupportedRecordVersion, read_record
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()

from lncrawler_api.verify.bodies import collect_offline
from lncrawler_api.verify.checks import (
    FAIL,
    GATE_CHECKS,
    GATE_SET,
    INFO,
    NA,
    PASS,
    Check,
    rejected,
    run_checks,
)
from lncrawler_api.verify.sources import VerifyError, find_record, library, run_live

if TYPE_CHECKING:
    from lncrawl.core.record import Record

__all__ = [
    "GATE_CHECKS",
    "Check",
    "RecordError",
    "Scorecard",
    "VerifyError",
    "load_record",
    "verify_live",
    "verify_offline",
]


class RecordError(Exception):
    """A file that is not a record this run can check (`record` fails, the rest is n/a)."""


def load_record(path: str | Path) -> Record:
    """The v3 record of a ``meta.json``, through `read_record`.

    ``read_record`` is the API's single entry point for a record and it only reads v3 files:
    a v2 file is refused with a clear error. A file that is not a record
    at all becomes a `RecordError`, which is the failing `record` line with every other
    check `n/a`.
    """
    try:
        meta = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise VerifyError(f"cannot read {path}: {error}") from error
    except ValueError as error:
        raise RecordError(f"not JSON: {error}") from error
    try:
        record = read_record(meta)
    except UnsupportedRecordVersion as error:
        raise RecordError(str(error)) from error
    except (ValueError, AttributeError, TypeError, KeyError) as error:
        # A pydantic ValidationError is a ValueError; a malformed record surfaces here too.
        raise RecordError(f"{type(error).__name__}: {error}") from error
    return record


@dataclass
class Scorecard:
    """One source's result: a verdict per check, plus what the run had to work with."""

    source: str
    mode: str
    checks: list[Check]
    # The meta.json a run read, or (live) the novel URL it crawled.
    record: str = ""
    language: str | None = None
    chapters: int = 0
    bodies_read: int = 0
    mtl_flags: dict[str, Any] = field(default_factory=dict)

    @property
    def failures(self) -> list[Check]:
        """The gate failures only: an informational check never appears here."""
        return [
            check
            for check in self.checks
            if check.verdict == FAIL and check.name in GATE_SET
        ]

    @property
    def passes(self) -> bool:
        """Derived from the gate set alone: no gate check failed (a gate `n/a` passes)."""
        return not self.failures

    @property
    def notes(self) -> list[Check]:
        """The informational findings: `info` checks whose threshold was not met."""
        return [
            check
            for check in self.checks
            if check.verdict == INFO and check.threshold == FAIL
        ]

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {PASS: 0, FAIL: 0, NA: 0, INFO: 0}
        for check in self.checks:
            counts[check.verdict] = counts.get(check.verdict, 0) + 1
        return counts

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "mode": self.mode,
            "record": self.record,
            "language": self.language,
            "chapters": self.chapters,
            "bodies_read": self.bodies_read,
            "verdict": PASS if self.passes else FAIL,
            "counts": self.counts(),
            # Additive only: every key a reader already parses (`name`, `verdict`,
            # `detail`, `value`) is still there, `verdict` now also carrying `info` for
            # the checks that used to say `pass`/`fail`. Two new keys per check: `gate`
            # (this check decides pass/fail) and `threshold` (the pass/fail outcome the
            # check's own threshold produced, as `verdict` read before), so an old
            # consumer that listed failing checks can move to `threshold` unchanged.
            "checks": [
                {
                    "name": check.name,
                    "verdict": check.verdict,
                    "gate": check.name in GATE_SET,
                    "threshold": check.threshold,
                    "detail": check.detail,
                    "value": check.value
                    if isinstance(check.value, (int, float))
                    else None,
                }
                for check in self.checks
            ],
            "mtl_flags": self.mtl_flags,
        }

    def to_text(self) -> str:
        """The scorecard as people read it: one line per check, then the verdict."""
        counts = self.counts()
        lines = [
            (
                f"{self.source} — {self.mode}, {self.chapters} chapters, "
                f"{self.bodies_read} bodies, language {self.language or 'unknown'}"
            ),
        ]
        for check in self.checks:
            lines.append(f"{check.verdict.upper():<5} {check.name:<17} {check.detail}")
        gate_failures = len(self.failures)
        notes = len(self.notes)
        lines.append(
            f"{self.source}: {gate_failures} gate failure{'s' if gate_failures != 1 else ''}, "
            f"{notes} note{'s' if notes != 1 else ''}, {counts[NA]} n/a "
            f"— {'PASS' if self.passes else 'FAIL'}"
        )
        return "\n".join(lines)


def verify_offline(source: str) -> Scorecard:
    """The scorecard of a record on disk, plus the bodies of its source folder."""
    path = find_record(source)
    label = path.parent.name if path.parent != library() else path.parent.parent.name
    try:
        record = load_record(path)
    except RecordError as error:
        return Scorecard(
            source=label,
            mode="offline",
            record=str(path),
            checks=rejected(str(error)),
        )
    bodies = collect_offline(record, path.parent)
    # ``adapted`` is live-only now: an offline record is a v3 file as written.
    checks, flags = run_checks(record, bodies, adapted=False)
    return Scorecard(
        source=label,
        mode="offline",
        record=str(path),
        language=record.novel.language,
        chapters=len(record.chapters),
        bodies_read=bodies.read,
        checks=checks,
        mtl_flags=flags,
    )


def verify_live(
    source: str,
    *,
    url: str | None = None,
    query: str | None = None,
    name: str | None = None,
    job_deadline: int | None = None,
) -> Scorecard:
    """The scorecard of one live crawl: the same checks, plus the live-only ones."""
    crawl = run_live(source, url=url, query=query, name=name, job_deadline=job_deadline)
    checks, flags = run_checks(
        crawl.record,
        crawl.bodies,
        live=True,
        search_results=crawl.search_results,
        browse_results=crawl.browse_results,
        cover_result=crawl.cover,
        adapted=True,
    )
    return Scorecard(
        source=getattr(crawl.crawler, "key", "") or source,
        mode="live",
        record=crawl.record.novel.url,
        language=crawl.record.novel.language,
        chapters=len(crawl.record.chapters),
        bodies_read=crawl.bodies.read,
        checks=checks,
        mtl_flags=flags,
    )
