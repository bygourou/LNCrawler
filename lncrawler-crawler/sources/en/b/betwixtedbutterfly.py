# -*- coding: utf-8 -*-
"""betwixtedbutterfly.com (Betwixted Translations) — human English translations on WordPress.

Live and readable, but about 60% of sampled chapters are locked: the chapter URL
redirects to the site's "Last Chapter" page. Most novels are therefore only
partially readable, so the source is disabled per the policy for sites where
more than half of the chapters are paywalled or locked.
"""

from lncrawl.core.crawler import Crawler


class BetwixtedButterflyCrawler(Crawler):
    is_disabled = True
    disable_reason = "More than half of the chapters are locked, and locked ones redirect to the 'Last Chapter' page; partial novels are not offered"
    base_url = ["https://betwixtedbutterfly.com/"]
    language = "en"

    def read_novel_info(self) -> None:
        raise NotImplementedError("Disabled: see disable_reason")

    def download_chapter_body(self, chapter) -> str:
        raise NotImplementedError("Disabled: see disable_reason")
