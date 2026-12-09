# -*- coding: utf-8 -*-
"""xtraordinarytl.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class XtraordinaryTLCrawler(Crawler):
    base_url = ["https://xtraordinarytl.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
