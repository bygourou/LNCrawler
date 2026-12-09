# -*- coding: utf-8 -*-
"""sakhyulations.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class SakhyulationsCrawler(Crawler):
    base_url = ["https://www.sakhyulations.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
