#!/usr/bin/env python3
"""Crawl multilingual translation-group directories for group name + own website.

Sources (each has its own subcommand):
  novelindex    novel-index.com/Teams (FR)      -> name, works count, domain in description
  miraik        miraik.jimdofree.com (ES)       -> name, [Página] link, no series count
  rodovia       rodoviadasnovels.com.br (PT-BR) -> name, novels count, JSON-LD sameAs
  novelreleases novelreleases.com/group (EN)    -> name, series count, "published at <domain>"
  otakuupdates  otakuupdates.com/groups          -> name, website field (10.8k groups)

Writes one JSON file per source in ~/.cache/nu-groups/multi/<source>.json:
  {"source","group","website","series","source_url"}
series is "" when the directory does not publish a count.
Liveness, manga/novel and the >5 series filter are left to build_multi_candidates.py
and the coordinator's triage.
"""

import argparse
import html as html_module
import json
import os
import re
import sys
import time
import urllib.parse

import curl_cffi.requests as creq

CACHE = os.path.expanduser("~/.cache/nu-groups/multi")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SOCIAL = (
    "facebook.",
    "twitter.",
    "x.com",
    "discord.gg",
    "discord.com",
    "instagram.",
    "youtube.",
    "t.me",
    "tiktok.",
    "wattpad.com",
    "patreon.com",
    "ko-fi.com",
    "buymeacoffee.com",
    "github.com",
    "google.",
    "schema.org",
    "w3.org",
)


def get(url, tries=3, timeout=40):
    for i in range(tries):
        try:
            r = creq.get(
                url, impersonate="chrome", timeout=timeout, headers={"User-Agent": UA}
            )
            if r.status_code == 200:
                return r.text
            print(f"  ! {r.status_code} {url}", file=sys.stderr)
        except Exception as e:
            print(f"  ! {e.__class__.__name__} {url}", file=sys.stderr)
        time.sleep(2 + 2 * i)
    return ""


def text_of(html):
    html = re.sub(r"<script.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<style.*?</style>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " | ", html)
    txt = txt.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", txt)


def domains(html, exclude=()):
    found = re.findall(r"https?://([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", html)
    out = []
    for d in found:
        d = d.lower().removeprefix("www.")
        if any(d == e or d.endswith("." + e) for e in exclude):
            continue
        if any(s in d for s in SOCIAL):
            continue
        if d not in out:
            out.append(d)
    return out


def save(source, rows):
    os.makedirs(CACHE, exist_ok=True)
    path = f"{CACHE}/{source}.json"
    with open(path, "w") as fh:
        json.dump(rows, fh, indent=1)
    print(f"{source}: {len(rows)} records -> {path}")
    return path


# ---------------------------------------------------------------- Novel-Index
def crawl_novelindex():
    base = "https://www.novel-index.com"
    page = get(f"{base}/Teams")
    links = list(dict.fromkeys(re.findall(r'href="(/Teams/[^"#]+)"', page)))
    print(f"novelindex: {len(links)} teams", file=sys.stderr)
    rows = []
    for n, link in enumerate(links, 1):
        url = base + urllib.parse.quote(link)
        html = get(url)
        if not html:
            continue
        title = re.search(r"<title>([^<]*)</title>", html)
        head = title.group(1) if title else ""
        name = re.split(r"\s+—", head)[0].strip()
        series = ""
        m = re.search(r"\((\d[\d\s]*) œuvres?\)", head) or re.search(
            r"(\d[\d\s]*) œuvre\(s\)", html
        )
        if m:
            series = int(m.group(1).replace(" ", ""))
        # Official links: the "Liens officiels" list holds the team's own site (title="Site internet — X")
        site = ""
        sec = re.search(r"Liens officiels</h2>(.*?)</ul>", html, re.DOTALL)
        if sec:
            for href, title in re.findall(
                r'<a[^>]+href="(https?://[^"]+)"[^>]*title="([^"]*)"', sec.group(1)
            ):
                d = urllib.parse.urlsplit(href).hostname or ""
                d = d.lower().removeprefix("www.")
                if any(s in d for s in SOCIAL) or not d:
                    continue
                if re.search(r"site internet", title, re.IGNORECASE):
                    site = href
                    break
                if not site:
                    site = href
        # fallback: the description often names the site ("liens de lecture vers <domaine>")
        if not site:
            dm = re.search(
                r"(?:vers|sur)\s+([a-z0-9][a-z0-9.-]*\.[a-z]{2,})",
                text_of(html),
                re.IGNORECASE,
            )
            if dm:
                site = "https://" + dm.group(1).lower()
        rows.append(
            {
                "source": "novelindex",
                "group": name,
                "website": site,
                "series": series,
                "source_url": url,
            }
        )
        print(f"  {n}/{len(links)} {name} series={series} site={site}", file=sys.stderr)
        time.sleep(0.8)
    return save("novelindex", rows)


# ------------------------------------------------------------------- MiraiK
def crawl_miraik():
    url = "https://miraik.jimdofree.com/inicio/grupos-traductores/"
    html = get(url)
    i = html.find("Traductores de Novelas")
    seg = html[i:]
    start = seg.find("<ol>")
    end = seg.find("</ol>", start)
    block = seg[start:end]
    items = re.findall(r"<li[^>]*>(.*?)</li>", block, re.DOTALL)
    print(f"miraik: {len(items)} list items", file=sys.stderr)
    rows = []
    for it in items:
        links = re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', it, re.DOTALL)
        page = next(
            (
                h
                for h, t in links
                if re.search(r"p[áa]gina|blog|site", t, re.IGNORECASE)
            ),
            "",
        )
        if not page:
            continue
        # name = text with the [Página] [Facebook] link labels removed
        label = re.sub(r"<a[^>]*>.*?</a>", " ", it, flags=re.DOTALL)
        label = re.sub(r"<[^>]+>", " ", label)
        label = re.sub(r"\[|\]", " ", label)
        label = re.sub(r"\s+", " ", html_module.unescape(label)).strip(" -–—\xa0")
        rows.append(
            {
                "source": "miraik",
                "group": label,
                "website": page,
                "series": "",
                "source_url": url,
            }
        )
    return save("miraik", rows)


# ------------------------------------------------------------------ Rodovia
def crawl_rodovia():
    base = "https://rodoviadasnovels.com.br"
    listing = get(f"{base}/grupos")
    slugs = list(dict.fromkeys(re.findall(r'href="(/grupos/[a-z0-9-]+)"', listing)))
    slugs = [s for s in slugs if not re.search(r"/grupos/page-", s)]
    print(f"rodovia: {len(slugs)} groups", file=sys.stderr)
    rows = []
    for slug in slugs:
        url = base + slug
        html = get(url)
        if not html:
            continue
        name = ""
        m = re.search(r'"name"\s*:\s*"([^"]{2,60})"', html)
        if m:
            name = m.group(1)
        site = ""
        same = re.search(r'"sameAs"\s*:\s*\[(.*?)\]', html)
        if same:
            for u in re.findall(r'\\?"(https?://[^"\\]+)\\?"', same.group(1)):
                d = urllib.parse.urlsplit(u).hostname or ""
                d = d.lower().removeprefix("www.")
                if d and not any(s in d for s in SOCIAL):
                    site = u
                    break
        txt = text_of(html)
        sm = re.search(r'(\d+)\\?",\\?" novels', html) or re.search(
            r"(\d+) novels", txt
        )
        series = int(sm.group(1)) if sm else ""
        rows.append(
            {
                "source": "rodovia",
                "group": name,
                "website": site,
                "series": series,
                "source_url": url,
            }
        )
        print(f"  {name} series={series} site={site}", file=sys.stderr)
        time.sleep(0.8)
    return save("rodovia", rows)


# ------------------------------------------------------------ Novelreleases
def crawl_novelreleases():
    url = "https://novelreleases.com/group"
    html = get(url)
    txt = re.sub(
        r"<[^>]+>", " ", re.sub(r"<script.*?</script>", " ", html, flags=re.DOTALL)
    )
    txt = re.sub(r"\s+", " ", txt.replace("&amp;", "&"))
    rows = []
    seen = set()
    for m in re.finditer(r"(\d[\d,]*) series\s+([\d,]+) releases", txt):
        series = int(m.group(1).replace(",", ""))
        before = txt[max(0, m.start() - 220) : m.start()]
        dm = re.search(
            r"published at\s+([a-z0-9][a-z0-9.-]*\.[a-z]{2,})", before, re.IGNORECASE
        )
        site = dm.group(1).lower() if dm else ""
        name = re.sub(r".*?(?:releases|series)\s+", "", before)
        name = re.sub(
            r"(?:https?://\S+|published at\s+\S+|Official English publisher\..*)",
            " ",
            name,
        )
        name = re.sub(r"\s+", " ", name).strip(" |.-")
        if not site:
            continue
        if site in seen:
            continue
        seen.add(site)
        rows.append(
            {
                "source": "novelreleases",
                "group": name,
                "website": f"https://{site}",
                "series": series,
                "source_url": url,
            }
        )
    return save("novelreleases", rows)


# ------------------------------------------------------------- OtakuUpdates
def crawl_otakuupdates():
    """The group list is an Inertia page: props.GroupList.data holds 60 rows per page.

    Rows carry `website` (and `website_override`); they do not carry a series count, so
    `series` stays empty here and is left to the counting pass.
    """
    base = "https://www.otakuupdates.com"
    url = f"{base}/groups"
    rows, seen = [], set()
    while url:
        html = get(url)
        if not html:
            break
        m = re.search(r'data-page="([^"]+)"', html)
        if not m:
            print("  ! no data-page payload", file=sys.stderr)
            break
        props = json.loads(html_module.unescape(m.group(1))).get("props") or {}
        listing = props.get("GroupList") or {}
        data = listing.get("data") or []
        for g in data:
            slug = g.get("slug")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            site = (g.get("website_override") or g.get("website") or "").strip()
            if site.lower() in ("none", "null"):
                site = ""
            rows.append(
                {
                    "source": "otakuupdates",
                    "group": g.get("name") or slug,
                    "website": site,
                    "series": "",
                    "source_url": f"{base}/group/{slug}",
                }
            )
        with_site = sum(1 for r in rows if r["website"])
        print(
            f"  page {listing.get('current_page')}/{listing.get('last_page')}: {len(data)} rows, "
            f"{with_site} with a site so far",
            file=sys.stderr,
        )
        nxt = listing.get("next_page_url") or ""
        url = nxt if nxt.startswith("http") else ""
        time.sleep(0.7)
    return save("otakuupdates", rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "source",
        choices=["novelindex", "miraik", "rodovia", "novelreleases", "otakuupdates"],
    )
    a = ap.parse_args()
    globals()[f"crawl_{a.source}"]()
