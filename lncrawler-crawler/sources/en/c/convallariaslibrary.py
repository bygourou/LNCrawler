# -*- coding: utf-8 -*-
"""convallariaslibrary.com — stub. Fictioneer theme; About page says the translation is made with machine translations and limited Japanese."""

from lncrawl.core.crawler import Crawler


class ConvallariasLibraryCrawler(Crawler):
    base_url = ["https://convallariaslibrary.com/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content — extremely low quality, intentionally excluded"
