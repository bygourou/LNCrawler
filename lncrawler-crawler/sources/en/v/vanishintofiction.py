# -*- coding: utf-8 -*-
"""vanishintofiction.com — English translations, Cloudflare-walled.

Triage: home and chapter pages return a Cloudflare challenge (curl_cffi 403) and headless Chromium stays on the challenge page at 12 seconds. The WP REST API is open but exposes only one uncategorized post and no novel type. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class VanishIntoFictionCrawler(Crawler):
    base_url = ["https://vanishintofiction.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cloudflare challenge on chapter and home pages, curl_cffi 403. The WP REST API exposes no novel or chapter content, one post only. Headless Chromium stays on the challenge page."
