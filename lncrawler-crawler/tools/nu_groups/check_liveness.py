#!/usr/bin/env python3
"""Check that each group site from groups.csv still answers, and classify it.

Requests ``https://<domain>/`` once per unique domain (16 in parallel) and writes
``$NU_GROUPS_DIR/groups_checked.csv``: the groups.csv rows plus ``http_status``,
``final_domain`` (after redirects), ``status`` (the verdict) and ``platform``.

Verdicts:
- ``alive``, ``alive (cloudflare)``, ``redirects`` (the final host differs): usable.
- ``parked``: the domain is for sale or parked.
- ``dead``: HTTP 404 or 5xx, or a connection error (``dead (<ExceptionName>)``).
- ``no domain``: NovelUpdates gave no site for the group.

Platform hosts (wordpress.com, blogspot.com...) are flagged, not removed.
``build_candidates.py`` drops them.

Run from ``lncrawler-crawler/``:

    python3 -I tools/nu_groups/check_liveness.py
"""

import csv
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from curl_cffi import requests

WORKERS = 16
TIMEOUT = 20
PARKED_RE = re.compile(
    r"domain (is|may be) for sale|buy this domain|parked free|sedoparking|hugedomains"
    r"|dan\.com|domain has expired|this domain is available",
    re.IGNORECASE,
)
PLATFORMS = (
    "wordpress.com",
    "blogspot.com",
    "wattpad.com",
    "webnovel.com",
    "ko-fi.com",
    "patreon.com",
    "medium.com",
    "scribblehub.com",
    "tumblr.com",
)
EXTRA_COLUMNS = ["http_status", "final_domain", "status", "platform"]


def output_dir() -> Path:
    """Directory holding all state. Override with the NU_GROUPS_DIR environment variable."""
    path = Path(os.environ.get("NU_GROUPS_DIR", "~/.cache/nu-groups")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def check_domain(domain: str) -> dict:
    """Request the site root and classify the answer."""
    result = {"http_status": "", "final_domain": "", "status": ""}
    if not domain:
        result["status"] = "no domain"
        return result
    try:
        response = requests.get(
            f"https://{domain}/",
            impersonate="chrome",
            timeout=TIMEOUT,
            allow_redirects=True,
        )
    except Exception as error:  # DNS, timeout, TLS: all count as dead
        result["status"] = f"dead ({type(error).__name__})"
        return result

    final = urlparse(response.url).netloc.lower().removeprefix("www.")
    result.update(http_status=response.status_code, final_domain=final)
    if PARKED_RE.search(response.text[:20000]):
        result["status"] = "parked"
    elif response.status_code >= 500 or response.status_code == 404:
        result["status"] = "dead"
    elif response.status_code in (403, 503) and "Just a moment" in response.text:
        result["status"] = "alive (cloudflare)"
    elif final != domain:
        result["status"] = "redirects"
    else:
        result["status"] = "alive"
    return result


def is_platform(domain: str) -> bool:
    return any(domain.endswith(platform) for platform in PLATFORMS)


def main() -> None:
    out = output_dir()
    groups_path = out / "groups.csv"
    if not groups_path.exists():
        sys.exit(f"{groups_path} not found, run resolve_groups.py first")
    with open(groups_path, newline="") as f:
        rows = list(csv.DictReader(f))

    domains = sorted({row["domain"] for row in rows})
    with ThreadPoolExecutor(WORKERS) as pool:
        results = dict(zip(domains, pool.map(check_domain, domains)))

    fields = list(rows[0].keys()) + EXTRA_COLUMNS
    with open(out / "groups_checked.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            result = results[row["domain"]]
            row.update(
                http_status=result["http_status"],
                final_domain=result["final_domain"],
                status=result["status"],
                platform="yes" if is_platform(row["domain"]) else "",
            )
            writer.writerow(row)
    print(Counter(result["status"] for result in results.values()))


if __name__ == "__main__":
    main()
