# -*- coding: utf-8 -*-
"""Rainy Lotus (rainylotus.com). Disabled: most chapters are coin-locked.

WordPress with the azurechronicles plugin (ac_novel / ac_chapter), same API as azurechronicles.com.
The per-novel list is /wp-json/azurechronicles/v2/novels/<id>/chapters, with access_reason per chapter.
"""

from lncrawl.core.crawler import Crawler


class RainyLotusCrawler(Crawler):
    base_url = [
        "https://rainylotus.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Paywall re-checked 2026-12-07 over the full catalog (83 novels, 9,162 chapters via the "
        "azurechronicles chapter API): 1,718 chapters (18.8 percent) are free. No novel reaches 80 percent "
        "free (0 of 83 fully free, 0 with zero free); 33 novels are at least 20 percent free and 5 at least "
        "50 percent (max 66 percent, 112 of 170). Locked chapters are coin-gated and their bodies return 403 "
        "to anonymous readers, so a live parser would be partial on every novel."
    )
