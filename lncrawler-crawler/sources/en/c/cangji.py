# -*- coding: utf-8 -*-
"""cangji.net (CangJi.NET) — fan translations of danmei novels from JJWXC.

WordPress site. Chapters are posts under ``/<novel>/<prefix>-cN/``. Since the
site moved to a purchase-gated model, most recent chapters are password-protected
per post ("Protected: ... This content is password-protected"). The gate needs
a JJWXC proof of purchase, not a free account, so no login path exists.

Measured over all 216 chapters in the sitemap: 143 (about 66%) are protected.
The source is disabled per the policy for sites where more than half of the
chapters are paywalled or locked.
"""

from lncrawl.core.crawler import Crawler


class CangJiCrawler(Crawler):
    is_disabled = True
    disable_reason = "About 66% of chapters are password-protected behind JJWXC proof of purchase; no free account path; partial novels are not offered"
    base_url = ["https://cangji.net/"]
    language = "en"

    def read_novel_info(self) -> None:
        raise NotImplementedError("Disabled: see disable_reason")

    def download_chapter_body(self, chapter) -> str:
        raise NotImplementedError("Disabled: see disable_reason")
