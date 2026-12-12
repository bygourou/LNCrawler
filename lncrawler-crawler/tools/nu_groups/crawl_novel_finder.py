#!/usr/bin/env python3
"""Collect translation groups from NovelFinder.

Phase 1 (directory): walk /groups?page=N (sorted by tracked series, most first)
and keep name, slug and series count of every group card.
Phase 2 (sites): for groups above a series threshold, fetch /groups/<slug> and
read the group's own website from its metrics bar.

Polite by design: one request at a time, a fixed delay between requests, and it
stops at the first 403/429/503 instead of trying to get around it.
Resumable: phase 2 caches each slug in sites.json.

Usage (run with -I so no local file shadows the stdlib):
    python3 -I nf_crawl.py directory
    python3 -I nf_crawl.py sites [--min-series 6]
"""

import argparse
import csv
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://novelfinder.net"
OUT = Path(os.path.expanduser("~/.cache/nu-groups/nf"))
DELAY = float(os.environ.get("NF_DELAY", "1.5"))
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": BASE + "/groups",
}
CARD_SPLIT = '<article class="groupDirectoryCard">'
CARD_SERIES = re.compile(r'<span class="metricPill">([\d,]+)<!-- --> series</span>')
CARD_LINK = re.compile(r'<a href="/groups/([^"]+)">([^<]*)</a>')
SITE_LINK = re.compile(r'<a href="(https?://[^"]+)"[^>]*class="groupMetricsBar__link"')
MANGA_WORDS = re.compile(
    r"\b(manga|manhwa|manhua|comic|webtoon|scanlation)\b", re.IGNORECASE
)
SKIP_HOSTS = ("novelfinder.net", "discord.gg")


class Blocked(Exception):
    pass


def get(url):
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        if err.code in (403, 429, 503):
            raise Blocked(f"HTTP {err.code} on {url}")
        raise


def parse_directory(page_html):
    rows = []
    for chunk in page_html.split(CARD_SPLIT)[1:]:
        series = CARD_SERIES.search(chunk)
        link = CARD_LINK.search(chunk)
        if not (series and link):
            continue
        rows.append(
            {
                "slug": link.group(1),
                "name": html.unescape(link.group(2)),
                "series": int(series.group(1).replace(",", "")),
            }
        )
    return rows


def crawl_directory() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows, seen = [], set()
    page = 1
    while True:
        url = f"{BASE}/groups" if page == 1 else f"{BASE}/groups?page={page}"
        page_rows = parse_directory(get(url))
        if not page_rows:
            break
        new = [r for r in page_rows if r["slug"] not in seen]
        if not new:
            # Past the last page the site repeats the final cards: stop here.
            break
        for r in new:
            seen.add(r["slug"])
        rows.extend(new)
        print(
            f"page {page}: {len(page_rows)} cards, total {len(rows)}",
            file=sys.stderr,
            flush=True,
        )
        page += 1
        time.sleep(DELAY)
    tmp = OUT / "directory.csv.tmp"
    with tmp.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["slug", "name", "series"])
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(OUT / "directory.csv")
    print(f"done: {len(rows)} groups -> {OUT / 'directory.csv'}", file=sys.stderr)


def group_site(page_html):
    match = SITE_LINK.search(page_html)
    if not match:
        return None
    url = html.unescape(match.group(1))
    return url if not any(h in url for h in SKIP_HOSTS) else None


def crawl_sites(min_series) -> None:
    directory = OUT / "directory.csv"
    with directory.open(newline="") as fh:
        groups = [r for r in csv.DictReader(fh) if int(r["series"]) >= min_series]
    cache_path = OUT / "sites.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    todo = [g for g in groups if g["slug"] not in cache]
    print(
        f"{len(groups)} groups over threshold, {len(todo)} to fetch",
        file=sys.stderr,
        flush=True,
    )
    for i, g in enumerate(todo, 1):
        try:
            page_html = get(f"{BASE}/groups/{g['slug']}")
        except Blocked as err:
            print(f"STOP: {err}. Progress saved; rerun later.", file=sys.stderr)
            break
        except urllib.error.URLError as err:
            print(f"skip {g['slug']}: {err}", file=sys.stderr)
            time.sleep(DELAY)
            continue
        cache[g["slug"]] = {
            "website": group_site(page_html),
            "manga_hint": bool(MANGA_WORDS.search(page_html)),
        }
        if i % 25 == 0:
            cache_path.write_text(json.dumps(cache, indent=1))
            print(f"{i}/{len(todo)} fetched", file=sys.stderr, flush=True)
        time.sleep(DELAY)
    cache_path.write_text(json.dumps(cache, indent=1))

    with (OUT / "groups_sites.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["slug", "name", "series", "website", "manga_hint"])
        for g in groups:
            info = cache.get(g["slug"])
            if info is None:
                continue
            writer.writerow(
                [
                    g["slug"],
                    g["name"],
                    g["series"],
                    info["website"] or "",
                    int(info["manga_hint"]),
                ]
            )
    print(f"wrote {OUT / 'groups_sites.csv'}", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("directory")
    sites = sub.add_parser("sites")
    sites.add_argument("--min-series", type=int, default=6)
    args = ap.parse_args()
    if args.cmd == "directory":
        crawl_directory()
    else:
        crawl_sites(args.min_series)


if __name__ == "__main__":
    main()
