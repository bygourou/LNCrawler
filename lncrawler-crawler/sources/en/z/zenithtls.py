# -*- coding: utf-8 -*-
"""ZenithTL (zenithtls.com). Disabled: chapter bodies are sealed ciphertext."""

from lncrawl.core.crawler import Crawler


class ZenithtlsCrawler(Crawler):
    base_url = [
        "https://zenithtls.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Chapter bodies are sealed ciphertext: the chapter page RSC payload carries sealedContent with v s iv and d fields, and the text is only decrypted client-side. Free chapters exist (price 0, e.g. chapter 43) but no plain text is served. Catalog 105 novels from /api/novels totalDocs; per-novel free and locked split not measured. Tested with curl_cffi on 2026-12-07."
    )
