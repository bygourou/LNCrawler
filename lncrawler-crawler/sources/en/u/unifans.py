# -*- coding: utf-8 -*-
"""app.unifans.io - membership platform SPA; creator content sits behind login."""
from lncrawl.core.crawler import Crawler


class UnifansCrawler(Crawler):
    base_url = ["https://app.unifans.io/"]
    language = "en"
    is_disabled = True
    disable_reason = "Membership SPA: creator content (labs_knight) is shown only after login or registration; no public novel list. Tested 2026-12-09: curl_cffi gets the SPA shell; headless Chromium redirects /c/labs_knight to /login. Per-novel paywall not measured because it needs a registered account, which was not created."
