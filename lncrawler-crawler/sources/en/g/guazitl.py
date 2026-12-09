# -*- coding: utf-8 -*-
"""guazitl.blogspot.com (Guazi) — English translations of Chinese web novels,
Blogger. Disabled: the novel pages say the projects are Patreon-exclusive
("This projects is currently Patreon exclusive contents, read chapters on
Patreon"), and the sampled novels are "Ongoing on Patreon". The free chapter
share was not measured per novel, so this is a stub, not a judgement of every
novel.
"""
from lncrawl.core.crawler import Crawler


class GuaziCrawler(Crawler):
    base_url = ["https://guazitl.blogspot.com/"]
    language = "en"
    is_disabled = True
    disable_reason = ("No chapter text on the site, measured 2026-12-09: the Blogger feed lists 37 posts, each a novel info page "
                      "(20-200 visible characters, title/author/tags/summary) linking to Patreon, Trakteer or KaryaKarsa for the chapters. "
                      "0 of 37 posts carry chapter text, so 0 free chapters; 3 novels sampled in full, and no MTL statement on them. "
                      "Method: Blogger JSON feed (curl_cffi scraper, one list request) and full post pages for 3 novels. "
                      "Below the 3-novel / 20% rule.")
