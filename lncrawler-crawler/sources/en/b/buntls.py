# -*- coding: utf-8 -*-
"""buntls.com - no novel content is reachable.

https answers with Cloudflare Error 526 (origin SSL certificate invalid);
http answers with the origin host's default hosting page.
"""
from lncrawl.core.crawler import Crawler


class BuntlsCrawler(Crawler):
    base_url = ["https://buntls.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cloudflare Error 526 on https (origin SSL certificate invalid); http gives the origin default hosting page; no novel list reachable. Tested 2026-12-09 with curl_cffi and headless Chromium. No challenge page shown and nothing solved."
