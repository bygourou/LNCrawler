# -*- coding: utf-8 -*-
"""storiesecho.com (Stories Echo) — Madara (wp-manga) novel site.

Novels are served at ``/manga/<slug>/``; the chapter list comes from the
``/ajax/chapters/`` POST. Coin-locked chapters are list rows without the
``free-chap`` class (class ``premium`` with ``coin-N``).

Triage: 32 of 56 chapters locked on one novel (the page meta says 118
chapters, the ajax list shows 56). Re-check on a second novel, "a-taste-for-you":
7 of 11 chapters locked, 4 free. Together about 58 percent of sampled chapters
are locked. The site is mostly paywalled, so no crawler is offered; this stub
stays disabled.
"""

from lncrawl.core.crawler import Crawler


class StoriesEchoCrawler(Crawler):
    base_url = ["https://storiesecho.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Mostly coin-locked: 318 of 499 chapter rows locked (64 percent) across 30 sampled novels; only 1 of 30 novels is fully free and 1 of 30 is at least 80 percent free"
