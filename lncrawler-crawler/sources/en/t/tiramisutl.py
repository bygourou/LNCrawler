# -*- coding: utf-8 -*-
"""tiramisutl.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class TiramisuTLCrawler(Crawler):
    base_url = ["https://tiramisutl.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
