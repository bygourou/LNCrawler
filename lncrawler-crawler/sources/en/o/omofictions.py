# -*- coding: utf-8 -*-
"""OmoFictions (omofictions.com) — officially licensed English BL web novels.

Verified 2026-10: the marketing site (Vercel/Next.js) is fully crawlable and the
public Translation API (https://api.omofictions.com) exposes series metadata:

    GET /api/v1/books/all-series            list + search (title, author, tags,
                                            cover, description, chapter count)
    GET /api/v1/books/{uuid}                full metadata + chapter list
    GET /api/v1/content/editions/{id}/chapters

but the chapter prose itself is login-gated:

    GET /api/v1/books/{uuid}/chapters/{cid}/content
        -> HTTP 401 {"code":"login_required"}

Every chapter (including ``is_free`` ones) returns 401 anonymously, and the
``/viewer/<slug>`` reader is client-rendered and fetches the same protected
endpoint. The only public text is a ~200-char teaser in ``chapters[].description``.

Since no chapter body can be retrieved without an account, this source is
disabled rather than shipped as a metadata-only crawler.
"""

import logging

from lncrawl.core.crawler import Crawler

logger = logging.getLogger(__name__)


class OmoFictionsCrawler(Crawler):
    base_url = "https://omofictions.com/"
    language = "en"

    is_disabled = True
    disable_reason = (
        "Mostly paywalled: 97.3% of chapters are locked and paid on 12 "
        "series, 1154 chapters, measured anonymously via /api/v1/books/{id}; only "
        "about 3 chapters per series are free. Logged in with a free account the "
        "share is the same: 3 free chapters per series, the rest must be bought "
        "with ducats, checked on 3 popular series."
    )
