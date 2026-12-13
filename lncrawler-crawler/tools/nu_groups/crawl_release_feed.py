#!/usr/bin/env python3
"""Find the groups that released recently, from the NovelUpdates homepage feed.

Walks the paginated homepage (``/?pg=N``) until a page repeats the previous one, and
counts the releases of each group. The homepage covers about ten days and needs no
login, so this is only a seed for ``resolve_groups.py``, which then covers the whole
group list.

Output: ``$NU_GROUPS_DIR/active_groups.json``, a mapping of group slug to
``{"name", "releases", "latest", "oldest"}``. ``latest`` and ``oldest`` are the feed
dates of the first and last release seen (the feed is sorted newest first).

Run from ``lncrawler-crawler/``:

    python3 -I tools/nu_groups/crawl_release_feed.py

See ``README.md`` in this folder for the whole pipeline.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

from curl_cffi import requests

BASE = "https://www.novelupdates.com"
MAX_PAGES = 1100  # safety stop; the repeated-page check ends the crawl much earlier
DELAY = 5  # seconds between pages, NovelUpdates answers 429 when called faster

# A date header ("<b>Monday, December 7, 2026</b>") or a group link, in page order.
FEED_RE = re.compile(
    r"<b>(\w+day, \w+ \d+, \d{4})</b>"
    r'|title="([^"]*)" href="https://www.novelupdates.com/group/([a-z0-9-]+)/"'
)


def output_dir() -> Path:
    """Directory holding all state. Override with the NU_GROUPS_DIR environment variable."""
    path = Path(os.environ.get("NU_GROUPS_DIR", "~/.cache/nu-groups")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def atomic_write(path: Path, text: str) -> None:
    """Write through a temporary file so an interrupted run never leaves a half-written file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def fetch(session: requests.Session, url: str) -> str | None:
    """GET a page with exponential backoff. Returns the HTML, or None after 8 failed tries
    (errors, rate limiting, or a Cloudflare challenge page)."""
    delay = 10
    for _ in range(8):
        try:
            response = session.get(url, timeout=30)
            if response.status_code == 200 and "Just a moment" not in response.text:
                return response.text
            print("status", response.status_code, url, flush=True)
        except Exception as error:  # network errors are retried like HTTP errors
            print("error", error, url, flush=True)
        time.sleep(delay)
        delay *= 2
    return None


def crawl(out: Path) -> None:
    session = requests.Session(impersonate="chrome")
    groups: dict[str, dict] = {}
    previous_page: list[str] | None = None
    for page in range(1, MAX_PAGES + 1):
        html = fetch(session, f"{BASE}/?pg={page}")
        if html is None:
            print("giving up at page", page, flush=True)
            break

        entries = FEED_RE.findall(html)
        slugs_on_page = [slug for _, _, slug in entries if slug]
        if (
            slugs_on_page == previous_page
        ):  # checked before counting, so a repeated page adds nothing
            print("page", page, "repeats the previous one, stopping", flush=True)
            break
        previous_page = slugs_on_page

        date = None
        for date_header, name, slug in entries:
            if date_header:
                date = date_header
                continue
            group = groups.setdefault(
                slug, {"name": name, "releases": 0, "latest": date, "oldest": date}
            )
            group["releases"] += 1
            group["oldest"] = date
        if page % 25 == 0:
            print("page", page, date, len(groups), flush=True)
            atomic_write(out / "active_groups.json", json.dumps(groups, indent=1))
        time.sleep(DELAY)

    atomic_write(out / "active_groups.json", json.dumps(groups, indent=1))
    print("done,", len(groups), "groups", flush=True)


def main() -> None:
    crawl(output_dir())


if __name__ == "__main__":
    sys.exit(main())
