# -*- coding: utf-8 -*-
"""Foxteller (foxteller.com). Disabled stub; see disable_reason."""

from lncrawl.core.crawler import Crawler


class FoxtellerCrawler(Crawler):
    base_url = [
        "https://foxteller.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = "Blocked 2026-12-09. Cloudflare answers 403 Just a moment to curl_cffi with verify=True and with verify=False. Playwright Chromium also stays on Just a moment with a 403, so no novel list, catalog or chapter data was reachable and the novel count and paywall share cannot be measured. Not solved, per policy. Re-test with curl_cffi and browser."
