# -*- coding: utf-8 -*-
"""Sky Novel Vault (skynovelvault.com). Disabled stub; see disable_reason."""

from lncrawl.core.crawler import Crawler


class SkyNovelVaultCrawler(Crawler):
    base_url = [
        "https://skynovelvault.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = ("Paywall, measured 2026-12-09: 60 novels in the WP categories API. 0 of 44 measured novels are >=80% free "
                      "(site's own 'Free up to Ch. N' marker: 200 chapters free on most, 31-200 on the rest; "
                      "free share about 5-69%). The 16 largest novels (over 1,221 chapters) were not measured; with a "
                      "free boundary never above 200 chapters they cannot reach 80%. Below the 3-novel / 20% rule. "
                      "Method: curl_cffi (scraper) on category list pages and the WP REST categories API; "
                      "wp-json posts returns 403 'Please read chapters on the website'. Headless-browser check not run.")
