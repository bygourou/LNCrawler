# -*- coding: utf-8 -*-
"""shallotnoodle.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class ShallotNoodleCrawler(Crawler):
    base_url = ["https://shallotnoodle.wordpress.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
