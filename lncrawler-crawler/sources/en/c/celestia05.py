# -*- coding: utf-8 -*-
"""Celestiatl (celestia05.wordpress.com) — WordPress.com blog of novel chapters.

The /about/ page says the translations are based on MTL ("This site is for fan
translation based on mtl so some meaning may be lost"), so the site is a stub
under SOURCE_GUIDE section 0. The feed (/feed/, 18 items) was checked, not implemented.
"""
from lncrawl.core.crawler import Crawler


class CelestiaCrawler(Crawler):
    base_url = ["https://celestia05.wordpress.com/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content: the /about/ page says the translations are based on MTL; intentionally excluded"
