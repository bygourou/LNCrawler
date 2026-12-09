# -*- coding: utf-8 -*-
"""watashiwasugoidesu.com — English translations, Cloudflare-walled.

Triage: home, chapter, wp-json and feed all return a Cloudflare challenge (curl_cffi 403) and headless Chromium stays on the challenge page at 12 seconds. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class WatashiWaSugoiDesuCrawler(Crawler):
    base_url = ["https://watashiwasugoidesu.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cloudflare challenge on all tested URLs, home, chapter, wp-json and feed, curl_cffi 403. Headless Chromium stays on the challenge page."
