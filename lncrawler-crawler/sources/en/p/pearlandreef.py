# -*- coding: utf-8 -*-
"""pearlandreef.com — English translations, Cloudflare-walled.

Triage: home, chapter and wp-json return a Cloudflare challenge (curl_cffi 403) and headless Chromium stays on the challenge page at 12 seconds. The /feed/ endpoint is open and lists 275 chapter links, but it only has description excerpts, not bodies. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class PearlAndReefCrawler(Crawler):
    base_url = ["https://pearlandreef.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cloudflare challenge on chapter and home pages, curl_cffi 403. The RSS feed lists chapters but has only excerpts, so no bodies. Headless Chromium stays on the challenge page."
