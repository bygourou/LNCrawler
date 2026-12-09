# -*- coding: utf-8 -*-
"""bcatranslation.com (BCA Translation) — Madara child theme (bcat-theme).

Novels are served at ``/novel/<slug>/``; the chapter list comes from the
``/ajax/chapters/`` POST. Flat ``/<slug>-chapter-N`` URLs are click-through
stubs that link to ``/novel/<slug>/chapter-N/``.

Paywall measurement (2026-12, 30 novels from /novel/page/N/, free / total from
each novel page's counter): none of the 30 is 80 percent free. 29 show about
21 to 24 free chapters out of 87 to 2,317 total; 24 of 30 are under 10 percent
free and the highest of those 29 is 25 percent (the-lady-and-her-mad-hound,
22 of 87). the-swordlit-wilds shows 172 of 279 (62 percent). That is below the live rule
(at least 3 novels, or 20 percent of the sample, at 80 percent free), so no
crawler is offered; this stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class BcaTranslationCrawler(Crawler):
    base_url = ["https://bcatranslation.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Mostly coin-locked. Per-novel free/total from the novel-page counter, 30 novels: 29 have about 21 to 24 free chapters each (24 of them under 10 percent free, e.g. let-the-sect-weep 21 of 1849, no-world-can-make-me-beg 21 of 285, sword-emperor-of-the-great 22 of 2238), and the-swordlit-wilds is 172 of 279 (62 percent). None reaches 80 percent free, so partial novels are not offered"
