# -*- coding: utf-8 -*-
"""ncs69.blogspot.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class Ncs69Crawler(Crawler):
    base_url = ["https://ncs69.blogspot.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
