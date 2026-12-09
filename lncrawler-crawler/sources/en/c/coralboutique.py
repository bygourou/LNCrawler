# -*- coding: utf-8 -*-
"""coralboutique.xyz — stub. Obfuscated JS Redirecting gate hides the site; no real page reached."""

from lncrawl.core.crawler import Crawler


class CoralBoutiqueCrawler(Crawler):
    base_url = ["https://coralboutique.xyz/"]
    language = "en"
    is_disabled = True
    disable_reason = "Blocked 2026-12-09. curl_cffi with verify=True fails on TLS (certificate CA gap), so the host is only reachable with verify=False, which answers 200 with a 5584-byte obfuscated JS page titled Redirecting and no novel list. Playwright Chromium with ignore HTTPS errors stays on Redirecting with a 660-byte HTML shell and no content. No novel, catalog or chapter data reached, so the number of novels and the paywall share cannot be measured. Re-test with curl_cffi and browser after the gate changes."
