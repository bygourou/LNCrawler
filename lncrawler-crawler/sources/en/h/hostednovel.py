# -*- coding: utf-8 -*-
"""hostednovel.com — English novels behind a token gate, no API.

Triage: the server sends only a preview of each chapter, about 350-590 words. Chapter 1 and chapter 2000 carry data-content-truncated=1, token_cost is 2-4 and is_unlocked is false, so the full text needs tokens. No API was found. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class HostedNovelCrawler(Crawler):
    base_url = ["https://hostednovel.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cloudflare challenge: scraper gets a 303 KB challenge page (200) and browser shows Just a moment..., not passed passively and not clicked. Earlier review: token gate, previews 350-590 words, token_cost 2-4, no API found. Tested 2026-12-09 (curl_cffi and headless browser)."
