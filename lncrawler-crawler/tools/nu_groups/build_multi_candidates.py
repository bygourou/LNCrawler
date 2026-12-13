# Build multi_candidates.csv from the multilingual directory crawls (multi/*.json).
# Same rules as build_nf_candidates.py / build_candidates.py:
#   - platform subdomains kept and tagged (hosted_on), bare platform roots dropped;
#   - domains already present in lncrawler-crawler/sources/ dropped;
#   - domains already queued in the NovelUpdates (candidates.csv) or NovelFinder
#     (nf/nf_candidates.csv) lists dropped, so the implementor does not redo them;
#   - only groups with more than 5 series are kept. Rows whose directory publishes
#     no series count go to multi_candidates_nocount.csv instead, for triage.
# Liveness, manga/novel and paywall are left to the coordinator's triage.
import csv
import glob
import json
import os
import re
from urllib.parse import urlsplit

O = os.path.expanduser("~/.cache/nu-groups")
MULTI = f"{O}/multi"
SRC = os.path.expanduser(
    "~/Desktop/DossierPersonnel/projets/lncrawler/lncrawler-crawler/sources"
)
PLATFORMS = (
    "wordpress.com",
    "blogspot.com",
    "tumblr.com",
    "medium.com",
    "scribblehub.com",
    "ko-fi.com",
    "patreon.com",
    "webnovel.com",
    "wattpad.com",
    "neocities.org",
    "carrd.co",
    "wixsite.com",
    "jimdofree.com",
    "weebly.com",
    "github.io",
)
MIN_SERIES = 6  # more than 5
# Checked 2026-12-09: no DNS record at all, so no site to crawl.
DEAD = {"reaperscans.fr", "phenixscans.fr"}
# Groups often list a contact channel or a directory instead of their site: dropped.
DROP = {
    "discord.gg",
    "discord.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "t.me",
    "telegram.me",
    "vk.com",
    "youtube.com",
    "tiktok.com",
    "linktr.ee",
    "mangadex.org",
    "comick.io",
    "mangaupdates.com",
    "novelupdates.com",
    "reddit.com",
    "otakuupdates.com",
    "novel-index.com",
    "novelfinder.net",
    "novelreleases.com",
    "rodoviadasnovels.com.br",
    "jimdofree.com",
    "baka-tsuki.org",
}

known = set()
for p in glob.glob(f"{SRC}/**/*.py", recursive=True):
    with open(p, errors="ignore") as fh:
        text = fh.read()
    for h in re.findall(r"https?://([a-zA-Z0-9.-]+)", text):
        known.add(h.lower().removeprefix("www."))

queued = set()
for path, col in (
    (f"{O}/candidates.csv", "domain"),
    (f"{O}/nf/nf_candidates.csv", "domain"),
):
    if os.path.exists(path):
        with open(path) as fh:
            for r in csv.DictReader(fh):
                queued.add((r.get(col) or "").lower().removeprefix("www."))


def host(url):
    d = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return d


def hosted_on(d):
    for p in PLATFORMS:
        if d.endswith("." + p):
            return p
    return ""


rows, nocount = [], []
seen = {}
for path in sorted(glob.glob(f"{MULTI}/*.json")):
    with open(path) as fh:
        loaded = json.load(fh)
    for r in loaded:
        d = host(r.get("website") or "")
        if not d:
            continue
        if d in PLATFORMS:  # the platform's own root, not a group site
            continue
        if d in known or d in queued or d in DEAD or d in DROP:
            continue
        series = r.get("series")
        row = {
            "domain": d,
            "group": r.get("group", ""),
            "series": series if series != "" else "",
            "website": r.get("website", ""),
            "hosted_on": hosted_on(d),
            "manga_hint": 0,
            "source": r.get("source", ""),
            "source_url": r.get("source_url", ""),
        }
        prev = seen.get(d)
        if prev is None or (
            series != "" and (prev["series"] == "" or series > prev["series"])
        ):
            seen[d] = row

for row in seen.values():
    if row["series"] == "":
        nocount.append(row)
    elif row["series"] >= MIN_SERIES:
        rows.append(row)
    # else: known to be too small (<6 series) -> dropped

rows.sort(key=lambda r: (-int(r["series"]), r["domain"]))
nocount.sort(key=lambda r: r["domain"])
cols = [
    "domain",
    "group",
    "series",
    "website",
    "hosted_on",
    "manga_hint",
    "source",
    "source_url",
]
for name, data in (
    ("multi_candidates.csv", rows),
    ("multi_candidates_nocount.csv", nocount),
):
    with open(f"{MULTI}/{name}", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(data)
    print(f"{len(data):4d} rows -> {MULTI}/{name}")
