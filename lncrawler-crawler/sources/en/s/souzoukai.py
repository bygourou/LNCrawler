# -*- coding: utf-8 -*-
"""souzoukai.home.blog: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class SouzoukaiCrawler(Crawler):
    base_url = ["https://souzoukai.home.blog/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
