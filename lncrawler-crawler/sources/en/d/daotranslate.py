# -*- coding: utf-8 -*-
"""daotranslate.com — stub. Cloudflare challenge (403) on the home page."""

from lncrawl.core.crawler import Crawler


class DaoTranslateCrawler(Crawler):
    base_url = ["https://daotranslate.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Blocked 2026-12-09. Cloudflare answers 403 Just a moment to curl_cffi with verify=True and with verify=False. Playwright Chromium also stays on Performing security verification, a Turnstile check that does not clear in headless mode, so no novel list, catalog or chapter data was reachable and the novel count and paywall share cannot be measured. Not solved, per policy. Re-test with curl_cffi and browser."
