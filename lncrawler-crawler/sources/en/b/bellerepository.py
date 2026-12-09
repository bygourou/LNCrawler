# -*- coding: utf-8 -*-
"""bellerepository.com — English translations, Cloudflare-walled.

Triage: home and chapter pages return a Cloudflare challenge (curl_cffi 403) and headless Chromium stays on the challenge page at 12 seconds. The WP REST API is open but has no novel or chapter content: only form and directory types and 4 empty categories. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class BelleRepositoryCrawler(Crawler):
    base_url = ["https://bellerepository.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cloudflare challenge on chapter and home pages, curl_cffi 403. The WP REST API has no novel or chapter content. Headless Chromium stays on the challenge page."
