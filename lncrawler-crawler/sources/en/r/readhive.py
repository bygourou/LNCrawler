# -*- coding: utf-8 -*-
"""readhive.org: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class ReadHiveCrawler(Crawler):
    base_url = ["https://readhive.org/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
