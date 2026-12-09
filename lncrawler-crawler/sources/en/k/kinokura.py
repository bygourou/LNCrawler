# -*- coding: utf-8 -*-
"""kinokura.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class KinokuraCrawler(Crawler):
    base_url = ["https://kinokura.wordpress.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
