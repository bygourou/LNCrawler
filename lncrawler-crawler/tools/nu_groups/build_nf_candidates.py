# Build nf_candidates.csv from the NovelFinder crawl (works mid-crawl: reads sites.json).
# Same host rules as build_candidates.py: platform subdomains kept, platform roots dropped,
# domains already in lncrawler-crawler/sources dropped. Liveness and novel/manga judgement
# are left to the coordinator's triage; manga_hint is only a note.
import csv
import glob
import json
import os
import re
from urllib.parse import urlsplit

O = os.path.expanduser("~/.cache/nu-groups")
NF = f"{O}/nf"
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
)
known = set()
for p in glob.glob(f"{SRC}/**/*.py", recursive=True):
    with open(p, errors="ignore") as fh:
        text = fh.read()
    for h in re.findall(r"https?://([a-zA-Z0-9.-]+)", text):
        known.add(h.lower().removeprefix("www."))


def hosted_on(d):
    for p in PLATFORMS:
        if d.endswith("." + p):
            return p
    return ""


with open(f"{NF}/directory.csv") as fh:
    directory = {r["slug"]: r for r in csv.DictReader(fh)}
with open(f"{NF}/sites.json") as fh:
    sites = json.load(fh)
best = {}
for slug, info in sites.items():
    if not info.get("website"):
        continue
    d = urlsplit(info["website"]).hostname or ""
    d = d.lower().removeprefix("www.")
    if not d or d in known or d in PLATFORMS:
        continue
    g = directory.get(slug, {})
    row = {
        "domain": d,
        "group": g.get("name", slug),
        "series": g.get("series", ""),
        "website": info["website"],
        "hosted_on": hosted_on(d),
        "manga_hint": int(bool(info.get("manga_hint"))),
        "nf_url": f"https://novelfinder.net/groups/{slug}",
    }
    if d not in best or int(row["series"] or 0) > int(best[d]["series"] or 0):
        best[d] = row
rows = sorted(best.values(), key=lambda r: -int(r["series"] or 0))
with open(f"{NF}/nf_candidates.csv", "w", newline="") as fh:
    w = csv.DictWriter(
        fh,
        fieldnames=[
            "domain",
            "group",
            "series",
            "website",
            "hosted_on",
            "manga_hint",
            "nf_url",
        ],
    )
    w.writeheader()
    w.writerows(rows)
print(len(rows), "NovelFinder candidates from", len(sites), "groups fetched")
