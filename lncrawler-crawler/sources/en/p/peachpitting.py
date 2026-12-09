# -*- coding: utf-8 -*-
"""peachpitting.com (Peach Pits) — English translations, WordPress.

Novels are served at ``/novel/<slug>/``; each chapter is a post titled
"Protected: Chapter N" when it is password-protected. The public
``/wp-json/wp/v2`` API works, but it withholds the body of protected posts.

Triage: 10 novels sampled, 320 of 360 chapter links protected (about 89 percent).
Only one sampled novel was fully free. The site is mostly paywalled, so no
crawler is offered; this stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class PeachPittingCrawler(Crawler):
    base_url = ["https://peachpitting.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Mostly password-protected: about 89 percent of sampled chapters are locked, 320 of 360 across 10 novels; partial novels are not offered"
