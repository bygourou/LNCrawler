#!/usr/bin/env python3
"""Build the list of group sites we could add as sources.

Reads ``groups_checked.csv`` and writes ``$NU_GROUPS_DIR/candidates.csv``, one row per
domain, keeping only the sites that:

- answered when checked (``alive``, ``alive (cloudflare)`` or ``redirects``),
- are not a hosting platform,
- are not already a source: neither the domain nor its final host appears in a URL in
  ``lncrawler-crawler/sources/**/*.py``.

Run from ``lncrawler-crawler/`` after ``check_liveness.py``:

    python3 -I tools/nu_groups/build_candidates.py
"""

import csv
import os
import re
import sys
from pathlib import Path

SOURCES_DIR = Path(__file__).resolve().parents[2] / "sources"
URL_HOST_RE = re.compile(r"https?://([a-zA-Z0-9.-]+)")
COLUMNS = [
    "domain",
    "final_domain",
    "group",
    "series",
    "last_release",
    "status",
    "sample_chapter_url",
    "nu_url",
]


def output_dir() -> Path:
    """Directory holding all state. Override with the NU_GROUPS_DIR environment variable."""
    path = Path(os.environ.get("NU_GROUPS_DIR", "~/.cache/nu-groups")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def supported_domains() -> set[str]:
    """Hosts that already appear in the crawler's sources."""
    hosts: set[str] = set()
    for path in SOURCES_DIR.rglob("*.py"):
        text = path.read_text(errors="ignore")
        hosts.update(h.lower().removeprefix("www.") for h in URL_HOST_RE.findall(text))
    return hosts


def main() -> None:
    out = output_dir()
    checked_path = out / "groups_checked.csv"
    if not checked_path.exists():
        sys.exit(f"{checked_path} not found, run check_liveness.py first")
    with open(checked_path, newline="") as f:
        rows = list(csv.DictReader(f))

    known = supported_domains()
    seen: set[str] = set()
    candidates = []
    for row in rows:
        domain = row["domain"]
        final = row["final_domain"] or domain
        if not domain or domain in seen:
            continue
        seen.add(domain)
        if domain in known or final in known or row["platform"]:
            continue
        if not row["status"].startswith(("alive", "redirects")):
            continue
        candidates.append(row)

    with open(out / "candidates.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        for row in candidates:
            writer.writerow([row[column] for column in COLUMNS])
    print(len(candidates), "candidates")


if __name__ == "__main__":
    main()
