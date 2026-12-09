# -*- coding: utf-8 -*-
"""Fam TL (famtl.vercel.app). Disabled: no public chapter list."""

from lncrawl.core.crawler import Crawler


class FamtlCrawler(Crawler):
    base_url = [
        "https://famtl.vercel.app/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Fam TL (Next.js app; data from famtlserver.vercel.app/api). Catalog and metadata are public (/api/book returned 200 with 8 Chinese web novels, /api/bookdata returned 200), but the chapter list endpoint /api/tl/novels/chapters returns 403 'Access denied' to a non-browser client. Tested 2026-12-09. Not bypassed."
    )
