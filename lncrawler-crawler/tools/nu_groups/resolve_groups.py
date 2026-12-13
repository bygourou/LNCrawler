#!/usr/bin/env python3
"""Sweep NovelUpdates group pages to find the big groups and their real websites.

For every group, the homepage feed groups first and then the whole group list, this reads
the group page while logged in and records:

- the number of series (``Series (N)``),
- the group's ``URL`` field,
- for groups with more than NU_MIN_SERIES series, the site the first release link
  redirects to (``/extnu/<id>/`` answers 302 to the group's own domain).

The release links only appear in the logged-in view, so the session cookies are required
(see ``README.md``).

Outputs in ``$NU_GROUPS_DIR`` (default ``~/.cache/nu-groups``):

- ``all_groups.txt``: every group slug from ``/groupslist/``, fetched once.
- ``group_details.json``: one record per slug and the resume cache. Slugs already present
  are skipped, so rerunning the script continues where it stopped.
- ``groups.csv``: the groups with more than NU_MIN_SERIES series, rewritten every 10 groups.
- ``sweep.done``: written only when the whole queue has been processed.

The run stops, keeping its cache, when the session is logged out or when a page keeps
failing.

Environment: NU_GROUPS_DIR, NU_MIN_SERIES (default 5), NU_DELAY (seconds between requests,
default 4). NovelUpdates answers 429 when it is called faster than about 6 requests a minute.

Run from ``lncrawler-crawler/``:

    python3 -I tools/nu_groups/resolve_groups.py
"""

import csv
import json
import os
import re
import sys
import time
from io import StringIO
from pathlib import Path
from urllib.parse import urljoin, urlparse

from curl_cffi import requests

BASE = "https://www.novelupdates.com"
GROUP_URL = BASE + "/group/{slug}/"
GROUPLIST_MAX_PAGES = 200
MIN_SERIES = int(os.environ.get("NU_MIN_SERIES", "5"))
DELAY = float(os.environ.get("NU_DELAY", "4"))
OK_STATUSES = (200, 301, 302, 303, 307, 308, 404)
SOURCES_DIR = Path(__file__).resolve().parents[2] / "sources"

SERIES_RE = re.compile(r"<td>Series \((\d+)\)</td>")
URL_FIELD_RE = re.compile(r"<td>URL</td>\s*<td>(.*?)</td>", re.DOTALL)
GROUP_NAME_RE = re.compile(r"<td>Group Name</td>\s*<td>(.*?)</td>", re.DOTALL)
HREF_RE = re.compile(r'href="([^"]+)"')
EXTNU_RE = re.compile(r'href="((?:https?:)?//www\.novelupdates\.com/extnu/\d+/?)"')
RELEASE_DATE_RE = re.compile(r'padding-left:5px;">(\d{2}/\d{2}/\d{2})</td>')
GROUPLIST_RE = re.compile(
    r'<li><a href="https://www.novelupdates.com/group/([^/"]+)/">'
)
URL_HOST_RE = re.compile(r"https?://([a-zA-Z0-9.-]+)")

CSV_COLUMNS = [
    "group",
    "nu_url",
    "series",
    "feed_releases",
    "last_release",
    "domain",
    "already_supported",
    "url_field",
    "sample_chapter_url",
]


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


def load_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def host(url: str) -> str:
    """Lowercase host without 'www.': 'https://www.Foo.com/x' -> 'foo.com'."""
    if "://" not in url:
        url = "https://" + url
    return urlparse(url).netloc.lower().removeprefix("www.")


def supported_domains() -> set[str]:
    """Hosts that already appear in the crawler's sources, i.e. the sites we support."""
    hosts: set[str] = set()
    for path in SOURCES_DIR.rglob("*.py"):
        text = path.read_text(errors="ignore")
        hosts.update(h.lower().removeprefix("www.") for h in URL_HOST_RE.findall(text))
    return hosts


def make_session(cookies_path: Path) -> requests.Session:
    """Browser-like session carrying the logged-in NovelUpdates cookies."""
    if not cookies_path.exists():
        sys.exit(
            f"{cookies_path} not found: export your NovelUpdates cookies first (see README.md)"
        )
    session = requests.Session(impersonate="chrome")
    for cookie in json.loads(cookies_path.read_text()):
        session.cookies.set(
            cookie["name"],
            cookie["value"],
            domain=cookie["domain"],
            path=cookie["path"],
        )
    return session


def get(session: requests.Session, url: str, **kwargs):
    """GET with exponential backoff on errors, rate limiting and Cloudflare challenges.
    Returns the response, or None after 8 failed tries."""
    delay = 10
    for _ in range(8):
        try:
            response = session.get(url, timeout=30, **kwargs)
            if (
                response.status_code in OK_STATUSES
                and "Just a moment" not in response.text
            ):
                return response
            print("status", response.status_code, url, flush=True)
        except Exception as error:  # network errors are retried like HTTP errors
            print("error", error, url, flush=True)
        time.sleep(delay)
        delay *= 2
    return None


def resolve_extnu(session: requests.Session, link: str) -> str | None:
    """Follow a NovelUpdates /extnu/<id>/ redirect to the group's own site. Returns that URL, or None."""
    url = urljoin(BASE, link)
    for _ in range(3):  # NovelUpdates may bounce through its own pages first
        response = get(session, url, allow_redirects=False)
        if response is None:
            return None
        location = response.headers.get("location")
        if not location:
            return None
        url = urljoin(url, location)
        if "novelupdates.com" not in urlparse(url).netloc:
            return url
    return None


def parse_group(slug: str, html: str) -> dict:
    """Extract the fields we need from a logged-in group page."""
    match = SERIES_RE.search(html)
    series = int(match.group(1)) if match else 0

    url_field = ""
    match = URL_FIELD_RE.search(html)
    if match:
        cell = match.group(1)
        anchor = HREF_RE.search(cell)
        if anchor:
            url_field = anchor.group(1)
        elif cell.strip() != "None":
            url_field = cell.strip()

    match = GROUP_NAME_RE.search(html)
    dates = RELEASE_DATE_RE.findall(html)
    return {
        "name": match.group(1).strip() if match else slug,
        "series": series,
        "url_field": url_field,
        "last_release": dates[0] if dates else "",
        "extnu_links": EXTNU_RE.findall(html),
    }


def fetch_group_list(session: requests.Session, path: Path) -> None:
    """Collect every group slug from /groupslist/ (alphabetical, 83 pages when this was written).
    Nothing is written if a page fails, so the next run retries the whole list."""
    slugs: list[str] = []
    for page in range(1, GROUPLIST_MAX_PAGES + 1):
        response = get(session, f"{BASE}/groupslist/?pg={page}")
        time.sleep(DELAY)
        if response is None:
            sys.exit(f"groupslist page {page} failed, rerun to retry")
        found = GROUPLIST_RE.findall(response.text)
        if not found or (
            slugs and found[-1] == slugs[-1]
        ):  # past the last page, or a repeat
            break
        slugs += found
        print("groupslist page", page, len(slugs), flush=True)
    atomic_write(path, "\n".join(dict.fromkeys(slugs)) + "\n")


def write_groups_csv(out: Path, cache: dict, feed: dict, supported: set[str]) -> None:
    """groups.csv: the groups above MIN_SERIES, biggest first."""
    rows = [
        (slug, record)
        for slug, record in cache.items()
        if record["series"] > MIN_SERIES
    ]
    rows.sort(key=lambda item: -item[1]["series"])
    lines = [CSV_COLUMNS]
    for slug, record in rows:
        lines.append(
            [
                record.get("name") or slug,
                GROUP_URL.format(slug=slug),
                record["series"],
                feed.get(slug, {}).get("releases", ""),
                record["last_release"],
                record["domain"],
                "yes" if record["domain"] in supported else "",
                record["url_field"],
                record["chapter_url"],
            ]
        )
    buffer = StringIO()
    csv.writer(buffer).writerows(lines)
    atomic_write(out / "groups.csv", buffer.getvalue())


def checkpoint(out: Path, cache: dict, feed: dict, supported: set[str]) -> None:
    atomic_write(out / "group_details.json", json.dumps(cache, indent=1))
    write_groups_csv(out, cache, feed, supported)


def main() -> None:
    out = output_dir()
    session = make_session(out / "cookies.json")
    feed = load_json(out / "active_groups.json", {})
    cache = load_json(out / "group_details.json", {})

    slugs_path = out / "all_groups.txt"
    if not slugs_path.exists():
        fetch_group_list(session, slugs_path)
    all_slugs = [
        line.strip() for line in slugs_path.read_text().splitlines() if line.strip()
    ]

    # Feed groups first, most releases first; then the rest of the alphabetical list.
    order = sorted(feed, key=lambda slug: -feed[slug].get("releases", 0))
    seen = set(order)
    order += [slug for slug in all_slugs if slug not in seen]
    supported = supported_domains()

    processed = 0
    try:
        for index, slug in enumerate(order):
            if slug in cache:
                continue
            response = get(session, GROUP_URL.format(slug=slug))
            time.sleep(DELAY)
            if response is None:
                print("giving up on", slug, "- rerun later to resume", flush=True)
                break

            if response.status_code == 404:
                cache[slug] = {
                    "series": 0,
                    "url_field": "",
                    "chapter_url": "",
                    "domain": "",
                    "last_release": "",
                    "name": slug,
                    "missing": True,
                }
            else:
                if "logout" not in response.text.lower():
                    print("not logged in any more, stopping", flush=True)
                    break
                info = parse_group(slug, response.text)
                chapter_url = ""
                if info["series"] > MIN_SERIES and info["extnu_links"]:
                    chapter_url = resolve_extnu(session, info["extnu_links"][0]) or ""
                    time.sleep(DELAY)
                domain = host(chapter_url) if chapter_url else ""
                if not domain and info["url_field"]:
                    domain = host(info["url_field"])
                cache[slug] = {
                    "series": info["series"],
                    "url_field": info["url_field"],
                    "chapter_url": chapter_url,
                    "domain": domain,
                    "last_release": info["last_release"],
                    "name": info["name"],
                }

            print(index, slug, cache[slug]["series"], cache[slug]["domain"], flush=True)
            processed += 1
            if processed % 10 == 0:
                checkpoint(out, cache, feed, supported)
        else:
            atomic_write(out / "sweep.done", "done\n")
            print("sweep done", flush=True)
    finally:
        checkpoint(out, cache, feed, supported)


if __name__ == "__main__":
    sys.exit(main())
