# -*- coding: utf-8 -*-
"""noicetranslations.com (Noice Translations) — Madara (wp-manga) novel site.

Novels are served at ``/manga/<slug>/``; the chapter list comes from the
``/ajax/chapters/`` POST. Coin-locked chapters are list rows without the
``free-chap`` class (class ``premium`` with ``coin-N``).

Triage: 264 of 300 chapters locked on one novel (88 percent). Re-check on a
second novel, "a-rich-second-generation-villain-cant-just-enjoy-life": 1041 of
1234 rows locked, 193 free (84 percent). Together 1305 of 1534 sampled chapters
(about 85 percent) are locked. The site is mostly paywalled, so no crawler is
offered; this stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class NoiceTranslationsCrawler(Crawler):
    base_url = ["https://noicetranslations.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Mostly coin-locked: 1652 of 2254 chapter rows locked (73 percent) across 30 sampled novels; none of 30 novels is fully free or at least 80 percent free"
