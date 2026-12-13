"""The daily live check: the only online gate this repo has.

Once a morning, for every source in
``lncrawler-crawler/sources/live_check.txt`` it runs ``verify <source> --live`` and keeps
one scorecard JSON per source plus one summary a human reads in a screen, in
``lncrawler-api/reports/live-check/<date>/``.

Modes:

  # monthly, by hand (see "the list" below)
  python manage.py live_check --write-list            # [--dry-run] [--list PATH]

  # daily (the scheduler's `live_check` task, from 06:00 local time)
  python manage.py live_check                          # [--list PATH] [--limit N]
                                                       # [--timeout SECONDS] [--force]

**The list.** `--write-list` writes the 100 `ExternalSource` rows with the most
`NovelFromSource` rows, plus 2 per template family not already in it, one identifier
(`ExternalSource.key`, else its `source_name`) per line. Two rules fix its shape:
count descending, identifier ascending as the tie-break, so the same data always gives
the same file, byte for byte; and a family is the template a crawler's MRO reaches
first that marks itself ``is_template`` (the `lncrawl.templates` building blocks — the
soup/browser bases and challenge mixins — carry no mark and are not families).
Only sources an *enabled* crawler serves take part: a top-100 read literally
includes disabled sites, which by definition cannot pass a live run — they would report
"could not run" every morning forever and teach everyone to ignore the exit code.
A registry that cannot be loaded falls back
to the unfiltered rows (fail-open, as `services.source_registry` is).

The list is regenerated **by hand, monthly**, and committed: it is a file in the repo,
so an automatic rewrite inside a prod container would silently diverge from the
checked-in copy. Running the daily check is the part worth automating.

**One novel per source, our DB's choice.** For each list entry this command picks a
novel URL from our own database — a `NovelFromSource` of that source (the
`ExternalSource` matched by `key` or `source_name`, case-insensitive and ignoring a
leading `www.`) — ordered by: (1) the number of its chapters with `has_content`,
descending; (2) the most recent `ReadingHistory.last_read_at` over its readers,
descending, novels never read last; (3) the lowest `NovelFromSource` pk — and passes
that row's `source_url` to `verify --live` as `--url`. Letting `verify` guess instead
made the daily check permanently noisy: a source whose browse/search returns nothing
sat in "could not run" every morning for a reason unrelated to the site being broken,
indistinguishable from a real outage (cyrisia.com, whose browse returns nothing).
Verifying against a novel we already crawled is deterministic and cheap, and it
measures what the daily check is for — is this source still working — not whether
`verify` can guess a novel. Only when the source has no `NovelFromSource` row with
`has_content` chapters does the run fall back to `verify`'s own selection (its first
`browse_novel` result, else its first search result), and the report line then
says `no crawled novel; fell back to search/browse`.

**Politeness and bounds.** Each source runs as a child ``manage.py verify`` process,
one at a time, sequentially. Inside that process every request still goes through the
crawler's own per-host gate — `TaskManager.domain_gate` in `lncrawl/core/taskman.py`,
the per-host semaphore plus the learnt 429/503 slowdown (`HostSlowdown`, 1 s doubling
to 60 s, halving after 10 clean responses) — because the child drives the crawler
exactly as a normal crawl does; this command adds no request path of its own. A child
is also what makes the per-source timeout enforceable: `subprocess.run(timeout=...)`
kills a hung source's process and the check moves on, reporting that source as
could-not-run. The slowdown state is per process, so it resets between sources: no
two list entries share a host (the list is deduplicated), so nothing shared is lost.

**The gate is not `verify`'s exit code.** `verify` exits 1 when *any* check
fails; the gate narrows the deciding checks to its clauses — the record validates (with
title its own gate check and ≥ 1 chapter included), sample bodies ≥ 50 words, no
near-duplicates among the samples, no line in ≥ 80 % of bodies, and live: the
language matches and the cover opens — and the rest (volumes, genres, gaps, …) report
as information. This command therefore classifies the scorecard JSON itself against
that gate, from the per-check `gate` / `threshold` / `verdict` fields `verify`
writes (a gate failure is `gate` with threshold/verdict `fail`; an informational
finding is a non-gate check whose threshold failed):

- **passed** — no check failed;
- **info-only** — only non-gate checks failed (reported, never gating);
- **gate-failed** — a gate check failed, named in the summary with its detail;
- **could-not-run** — no scorecard: the site was unreachable, `verify` exited 2, the
  process timed out, or it wrote no readable JSON. Never a pass.

Exit codes: 0 when every source passed or was info-only; 1 when a gate check failed
for at least one source; 2 when no gate failed but at least one source could not run
(a gate failure dominates when both happen). A completed day's report is never
clobbered by a second run: `--force` is required, and says so.
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import BaseCommand, CommandParser
from django.db.models import Count, F, Max, Q
from django.utils import timezone

from lncrawler_api.models import NovelFromSource
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()

PASSED = "passed"
INFO_ONLY = "info-only"
GATE_FAILED = "gate-failed"
COULD_NOT_RUN = "could-not-run"

FALLBACK_NOTE = "no crawled novel; fell back to search/browse"

SUMMARY_NAME = "summary.txt"
LIVE_CHECK_HOUR = 6
DEFAULT_TIMEOUT = 600
DEFAULT_TOP = 100
DEFAULT_PER_FAMILY = 2

_FILE_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class SourceOutcome:
    source: str
    status: str
    reason: str = ""
    gate_failures: list[str] = field(default_factory=list)
    muted_by_na: bool = False
    json_path: str = ""
    novel_url: str = ""
    fell_back: bool = False


def default_list_path() -> Path:
    """`lncrawler-crawler/sources/live_check.txt`, wherever the crawler package lives."""
    try:
        from lncrawl.constants import SOURCES_DIR

        return Path(SOURCES_DIR) / "live_check.txt"
    except Exception:  # noqa: BLE001 -- fall back to the settings-relative path
        return (
            Path(settings.BASE_DIR).parent
            / "lncrawler-crawler"
            / "sources"
            / "live_check.txt"
        )


def default_reports_dir() -> Path:
    """`lncrawler-api/reports/live-check/` (BASE_DIR is `lncrawler-api/`)."""
    return Path(settings.BASE_DIR) / "reports" / "live-check"


def summary_path(reports_dir: Path, day: date) -> Path:
    return Path(reports_dir) / day.isoformat() / SUMMARY_NAME


def template_family(cls: type[Any]) -> str | None:
    """The template family of a crawler: its first marked template ancestor's module.

    The building blocks under `lncrawl.templates.soup` / `.browser` and the challenge
    mixins carry no `is_template` mark of their own, so a Madara source reached through
    them names `lncrawl.templates.madara` (or `madara_tl`, whichever the MRO meets
    first), and a source built only on a generic base names no family.
    """
    for klass in cls.__mro__[1:]:
        if klass.__dict__.get("is_template"):
            return klass.__module__
    return None


def registry_handles(cls: type[Any]) -> set[str]:
    """The normalized names a crawler answers to: its key, its name, its base hosts."""
    from lncrawler_api.utils.lncrawler_paths import normalize_source_name

    names: list[Any] = [getattr(cls, "key", ""), getattr(cls, "source_name", "")]
    base_urls = getattr(cls, "base_url", []) or []
    if isinstance(base_urls, str):
        base_urls = [base_urls]
    for url in base_urls:
        names.append(urlsplit(str(url)).hostname or "")
    return {normalized for name in names if (normalized := normalize_source_name(name))}


def load_enabled_families() -> dict[str, str | None] | None:
    """Every handle of an enabled crawler -> its template family (or None).

    Disabled crawlers register nothing (the module docstring says why). Returns None
    when the registry cannot be loaded at all, so the caller can fall back to the
    unfiltered rows instead of writing an empty list.
    """
    from lncrawler_api.services.source_registry import crawler_enabled

    try:
        from lncrawl.core.sources import crawler_list, load_sources

        load_sources()
    except Exception:  # noqa: BLE001 -- fail open: the caller falls back to the unfiltered rows
        return None
    families: dict[str, str | None] = {}
    for cls in crawler_list:
        if not crawler_enabled(cls):
            continue
        family = template_family(cls)
        for handle in registry_handles(cls):
            families[handle] = family
    return families


class SourceRow(TypedDict):
    identifier: str
    count: int
    enabled: bool
    family: str | None


def build_live_check_list(
    rows: Iterable[SourceRow],
    top: int = DEFAULT_TOP,
    per_family: int = DEFAULT_PER_FAMILY,
) -> list[str]:
    """The list's identifiers, in a fixed order, from per-source rows.

    Each row is a mapping with `identifier`, `count`, `enabled` and `family`. Order:
    the top `top` by count (identifier ascending breaks ties), then, per family in
    alphabetical order, up to `per_family` more by the same ranking. Deduplicated by
    identifier; the same rows in any input order give the same list.
    """
    ranked = sorted(
        (row for row in rows if row["enabled"]),
        key=lambda row: (-row["count"], row["identifier"]),
    )
    selected: list[str] = []
    seen: set[str] = set()

    def take(row: SourceRow) -> None:
        if row["identifier"] not in seen:
            seen.add(row["identifier"])
            selected.append(row["identifier"])

    for row in ranked:
        if len(selected) >= top:
            break
        take(row)
    for family in sorted({row["family"] for row in ranked if row["family"]}):
        added = 0
        for row in ranked:
            if added >= per_family:
                break
            if row["family"] == family and row["identifier"] not in seen:
                take(row)
                added += 1
    return selected


def source_rows(
    enabled_families: dict[str, str | None] | None = None,
) -> list[SourceRow]:
    """One row per `ExternalSource` with novels: identifier, novel count, family, enabled."""
    from lncrawler_api.models import ExternalSource
    from lncrawler_api.utils.lncrawler_paths import normalize_source_name

    if enabled_families is None:
        enabled_families = load_enabled_families()
    rows: list[SourceRow] = []
    queryset = (
        ExternalSource.objects.annotate(novel_count=Count("novels"))
        .filter(novel_count__gte=1)
        .values("source_name", "key", "novel_count")
    )
    for row in queryset:
        identifier = (row["key"] or row["source_name"] or "").strip()
        if not identifier:
            continue
        if enabled_families is None:
            enabled, family = True, None
        else:
            # The row's own name may be an alias host of its crawler, so both
            # handles get a chance to resolve it.
            handles = [
                handle
                for handle in (
                    normalize_source_name(identifier),
                    normalize_source_name(row["source_name"]),
                )
                if handle
            ]
            enabled = any(handle in enabled_families for handle in handles)
            family = next(
                (
                    enabled_families[handle]
                    for handle in handles
                    if handle in enabled_families
                ),
                None,
            )
        rows.append(
            {
                "identifier": identifier,
                "count": row["novel_count"],
                "enabled": enabled,
                "family": family if enabled else None,
            }
        )
    return rows


def dedupe_sources(sources: Iterable[str]) -> list[str]:
    """List entries with the same host (after normalization) kept only once.

    Two entries naming one host — an exact repeat, or `www.` / case / separator
    variants of it — are one source to verify, however their `ExternalSource` rows
    spell it; the first spelling wins and the order is otherwise preserved.
    """
    from lncrawler_api.utils.lncrawler_paths import normalize_source_name

    seen: set[str] = set()
    kept: list[str] = []
    for source in sources:
        host = normalize_source_name(source) or source.strip().lower()
        if host not in seen:
            seen.add(host)
            kept.append(source)
    return kept


def best_crawled_novel(source: str) -> NovelFromSource | None:
    """The `NovelFromSource` of `source` to verify against, or None (see docstring).

    Ordering, exactly: `has_content` chapter count descending, then the latest
    `ReadingHistory.last_read_at` descending with never-read novels last, then the
    lowest pk. The source is matched on its `ExternalSource` by `key` or
    `source_name`, case-insensitively and ignoring a leading `www.`, so two rows of
    the same host pool their novels into this one pick. The chapter count is
    `distinct` because the reader join would otherwise multiply it.
    """
    entry = (source or "").strip().lower()
    if not entry:
        return None
    bare = entry.removeprefix("www.")
    match = Q()
    for variant in {entry, bare, f"www.{bare}"}:
        match |= Q(external_source__key__iexact=variant)
        match |= Q(external_source__source_name__iexact=variant)
    return (
        NovelFromSource.objects.filter(match)
        .exclude(source_url="")
        .annotate(
            content_count=Count(
                "chapters", filter=Q(chapters__has_content=True), distinct=True
            ),
            last_read_at=Max("read_by_users__last_read_at"),
        )
        .filter(content_count__gte=1)
        .order_by("-content_count", F("last_read_at").desc(nulls_last=True), "pk")
        .first()
    )


def crawled_novel_url(source: str) -> str | None:
    """The `--url` for `source` from our DB (see the module docstring), or None."""
    novel = best_crawled_novel(source)
    if novel is None:
        return None
    return (novel.source_url or "").strip() or None


def read_list(path: str | Path) -> list[str]:
    """The list file: one source per line, blanks and `#` comments ignored."""
    lines: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if entry and not entry.startswith("#"):
            lines.append(entry)
    return lines


def _one_line(text: Any, limit: int = 240) -> str:
    flattened = " ".join(str(text or "").split())
    return flattened if len(flattened) <= limit else flattened[: limit - 1] + "…"


def _stderr_reason(stderr: str | None) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    return _one_line(lines[-1]) if lines else "no output from verify"


def _is_gate(check: dict[str, Any]) -> bool:
    """The scorecard's `gate` flag, as `verify` writes it on every check."""
    return bool(check.get("gate"))


def _threshold_failed(check: dict[str, Any]) -> bool:
    """Gate or not, did this check's own threshold fail (not just its verdict)?

    A non-gate check that misses its threshold reports verdict `info`, so `threshold`
    is the failure signal.
    """
    return check.get("threshold") == "fail"


def _gate_failed(check: dict[str, Any]) -> bool:
    return _is_gate(check) and (
        _threshold_failed(check) or check.get("verdict") == "fail"
    )


def _info_failed(check: dict[str, Any]) -> bool:
    return not _is_gate(check) and _threshold_failed(check)


def classify_run(source: str, payload: dict[str, Any]) -> SourceOutcome:
    """One scorecard JSON -> its outcome (see the module docstring).

    Classified from the scorecard's own fields: a gate failure is a gate check whose
    threshold (equivalently its verdict) is `fail`; an informational finding is a
    non-gate check whose threshold failed while its verdict reads `info`.
    """
    checks = payload.get("checks", [])
    muted = any(
        _is_gate(check)
        and (check.get("verdict") == "n/a" or check.get("threshold") == "n/a")
        for check in checks
    )
    gate_failures = [
        f"{check.get('name')} — {_one_line(check.get('detail'))}"
        for check in checks
        if _gate_failed(check)
    ]
    # No separate "≥ 1 chapter" clause: `verify`'s title gate check already fails
    # a record with zero chapters (and a rejected record fails its `record` check),
    # and `payload['chapters']` is that same record's chapter count.
    if gate_failures:
        return SourceOutcome(
            source, GATE_FAILED, "; ".join(gate_failures), gate_failures, muted
        )
    info_failures = [
        f"{check.get('name')} — {_one_line(check.get('detail'))}"
        for check in checks
        if _info_failed(check)
    ]
    if info_failures:
        return SourceOutcome(source, INFO_ONLY, "; ".join(info_failures), [], muted)
    return SourceOutcome(source, PASSED, "", [], muted)


Runner = Callable[..., subprocess.CompletedProcess[str]]


def default_runner(
    source: str, json_path: str | Path, timeout: float, novel_url: str | None = None
) -> subprocess.CompletedProcess[str]:
    """One `verify --live` in a child process, so its timeout can kill it.

    `novel_url` (our DB's pick, see `crawled_novel_url`) is passed as `--url`; without
    one, `verify`'s own search/browse selection applies. Returns the
    `CompletedProcess`; a timeout propagates as `subprocess.TimeoutExpired` with the
    child already killed.
    """
    argv = [sys.executable, "manage.py", "verify", source, "--live"]
    if novel_url:
        argv += ["--url", novel_url]
    argv += ["--json", str(json_path)]
    return subprocess.run(  # noqa: S603 -- fixed argv; source and novel_url come from the local list / our DB
        argv,
        cwd=str(settings.BASE_DIR),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def run_source(
    source: str,
    json_path: str | Path,
    timeout: float,
    runner: Runner = default_runner,
    novel_url: str | None = None,
    fell_back: bool = False,
) -> SourceOutcome:
    """Run `verify --live` for one source and classify whatever it leaves behind.

    `verify`'s exit code is only a sanity signal here (0/1 made a scorecard, 2 did
    not): the classification comes from the JSON, so a source whose only failures
    are informational exits 1 in the child and is still info-only here. `novel_url` is
    handed to the runner (and thus to `verify --url`); `fell_back` records that the
    caller found no crawled novel and let `verify` choose, so the report can say so.
    """

    def finish(outcome: SourceOutcome) -> SourceOutcome:
        outcome.novel_url = novel_url or ""
        outcome.fell_back = fell_back
        return outcome

    try:
        result = runner(source, json_path, timeout, novel_url=novel_url)
    except subprocess.TimeoutExpired:
        return finish(
            SourceOutcome(
                source, COULD_NOT_RUN, f"timed out after {timeout}s (verify was killed)"
            )
        )
    except OSError as error:
        return finish(
            SourceOutcome(source, COULD_NOT_RUN, f"could not start verify: {error}")
        )
    if result.returncode not in (0, 1):
        return finish(
            SourceOutcome(
                source,
                COULD_NOT_RUN,
                f"verify exited {result.returncode}: {_stderr_reason(getattr(result, 'stderr', ''))}",
            )
        )
    try:
        payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return finish(
            SourceOutcome(
                source,
                COULD_NOT_RUN,
                f"verify exited {result.returncode} but wrote no readable scorecard",
            )
        )
    outcome = classify_run(source, payload)
    outcome.json_path = str(json_path)
    return finish(outcome)


def exit_code(outcomes: Iterable[SourceOutcome]) -> int:
    """0: all passed/info-only. 1: a gate failed somewhere. 2: something could not run."""
    if any(outcome.status == GATE_FAILED for outcome in outcomes):
        return 1
    if any(outcome.status == COULD_NOT_RUN for outcome in outcomes):
        return 2
    return 0


def render_summary(day: date, outcomes: list[SourceOutcome], timeout: float) -> str:
    """The one-screen summary: counts first, then every non-pass with its reason.

    Columns, in order: the date; one counts line (`ran passed info-only gate-failed
    could-not-run muted-by-n/a`, where muted-by-n/a counts the ran sources with at
    least one gate check reported `n/a`); then one section per outcome bucket, each
    naming its sources — gate failures with their check names, could-not-run with why
    it could not run (a timeout says so), info-only with its failing check, and the
    passed names last, comma-separated so they cost one or two lines. A source
    verified by `verify`'s own selection (`fell_back`) carries FALLBACK_NOTE on its
    line — appended to its reason, or, for a pass, on its own line under the names.
    """
    by_status = {
        status: [o for o in outcomes if o.status == status]
        for status in (PASSED, INFO_ONLY, GATE_FAILED, COULD_NOT_RUN)
    }
    muted = sum(1 for outcome in outcomes if outcome.muted_by_na)
    lines = [
        f"Live check {day.isoformat()} — verify --live, per-source timeout {timeout}s",
        (
            f"ran: {len(outcomes)}  passed: {len(by_status[PASSED])}  "
            f"info-only: {len(by_status[INFO_ONLY])}  gate-failed: {len(by_status[GATE_FAILED])}  "
            f"could-not-run: {len(by_status[COULD_NOT_RUN])}  muted-by-n/a: {muted}"
        ),
        "",
    ]
    for status, heading in (
        (GATE_FAILED, "gate-failed"),
        (COULD_NOT_RUN, "could-not-run"),
        (INFO_ONLY, "info-only"),
    ):
        group = by_status[status]
        lines.append(f"{heading} ({len(group)}):")
        for outcome in group:
            line = (
                f"  - {outcome.source}: {outcome.reason}"
                if outcome.reason
                else f"  - {outcome.source}"
            )
            if outcome.fell_back:
                line += f" ({FALLBACK_NOTE})"
            lines.append(line)
    lines.append(f"passed ({len(by_status[PASSED])}):")
    lines.append("  " + ", ".join(outcome.source for outcome in by_status[PASSED]))
    for outcome in by_status[PASSED]:
        if outcome.fell_back:
            lines.append(f"  - {outcome.source}: {FALLBACK_NOTE}")
    return "\n".join(lines) + "\n"


def scorecard_filename(source: str, taken: set[str]) -> str:
    """`<source>.json`, made filesystem-safe and unique within the day's folder."""
    stem = _FILE_SAFE.sub("_", source).strip("._") or "source"
    name = f"{stem}.json"
    counter = 2
    while name in taken:
        name = f"{stem}_{counter}.json"
        counter += 1
    taken.add(name)
    return name


def _write_atomic(path: str | Path, payload: str) -> None:
    from lncrawl.utils.atomic import atomic_write

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, payload)


class Command(BaseCommand):
    help = "The daily live check: --write-list regenerates the list monthly; otherwise run it."
    requires_system_checks = ()

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--write-list",
            action="store_true",
            help="write the list (top 100 + 2 per template family) and exit",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="with --write-list: print the list instead of writing it",
        )
        parser.add_argument(
            "--list",
            dest="list_path",
            default=None,
            help="the list file (default: sources/live_check.txt)",
        )
        parser.add_argument(
            "--reports-dir",
            default=None,
            help="report root (default: reports/live-check/)",
        )
        parser.add_argument(
            "--date", default=None, help="report date YYYY-MM-DD (default: today)"
        )
        parser.add_argument(
            "--top",
            type=int,
            default=DEFAULT_TOP,
            help="how many sources by novel count (default 100)",
        )
        parser.add_argument(
            "--per-family",
            type=int,
            default=DEFAULT_PER_FAMILY,
            help="extra sources per template family (default 2)",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=DEFAULT_TIMEOUT,
            help="per-source timeout in seconds (default 600)",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="run only the first N sources of the list",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="overwrite a completed report for the date",
        )

    def handle(self, *args: str, **options: Any) -> None:
        list_path = (
            Path(options["list_path"]) if options["list_path"] else default_list_path()
        )
        if options["write_list"]:
            sys.exit(self._write_list(list_path, options))
        sys.exit(self._run(list_path, options))

    def _write_list(self, list_path: Path, options: dict[str, Any]) -> int:
        entries = build_live_check_list(
            source_rows(), top=options["top"], per_family=options["per_family"]
        )
        payload = "".join(f"{entry}\n" for entry in entries)
        if options["dry_run"]:
            self.stdout.write(payload, ending="")
        else:
            _write_atomic(list_path, payload)
            self.stdout.write(
                f"live_check: wrote {len(entries)} source(s) to {list_path}"
            )
        return 0

    def _run(
        self, list_path: Path, options: dict[str, Any], runner: Runner | None = None
    ) -> int:
        runner = runner or default_runner
        try:
            sources = read_list(list_path)
        except OSError as error:
            self.stderr.write(f"live_check: cannot read {list_path}: {error}")
            return 2
        sources = dedupe_sources(sources)
        if options["limit"] is not None:
            sources = sources[: options["limit"]]
        if not sources:
            self.stderr.write(f"live_check: {list_path} names no source")
            return 2
        try:
            day = (
                date.fromisoformat(options["date"])
                if options["date"]
                else timezone.localdate()
            )
        except ValueError:
            self.stderr.write(
                f"live_check: --date must be YYYY-MM-DD, not {options['date']!r}"
            )
            return 2
        reports_dir = (
            Path(options["reports_dir"])
            if options["reports_dir"]
            else default_reports_dir()
        )
        report_dir = reports_dir / day.isoformat()
        summary = report_dir / SUMMARY_NAME
        if summary.exists() and not options["force"]:
            self.stderr.write(
                f"live_check: {summary} already exists; refusing to clobber it (use --force)"
            )
            return 2

        report_dir.mkdir(parents=True, exist_ok=True)
        taken: set[str] = set()
        outcomes: list[SourceOutcome] = []
        for source in sources:
            json_path = report_dir / scorecard_filename(source, taken)
            novel_url = crawled_novel_url(source)
            outcome = run_source(
                source,
                json_path,
                options["timeout"],
                runner=runner,
                novel_url=novel_url,
                fell_back=novel_url is None,
            )
            outcomes.append(outcome)
            detail = f": {outcome.reason}" if outcome.reason else ""
            if outcome.fell_back:
                detail += f" ({FALLBACK_NOTE})"
            self.stdout.write(f"live_check: {source} {outcome.status}{detail}")

        _write_atomic(summary, render_summary(day, outcomes, options["timeout"]))
        code = exit_code(outcomes)
        verdict = {
            0: "no gate failed",
            1: "a gate check failed",
            2: "something could not run",
        }[code]
        self.stdout.write("")
        self.stdout.write(render_summary(day, outcomes, options["timeout"]), ending="")
        self.stdout.write(f"live_check: {report_dir} — {verdict}, exit {code}")
        return code
