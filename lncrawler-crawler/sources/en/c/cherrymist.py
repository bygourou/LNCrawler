# -*- coding: utf-8 -*-
"""cherrymist.cafe — Vite SPA over a public JSON API (/api/series, /api/chapters).

The catalog and chapter list are open, but chapter bodies (/api/chapters/<id>)
come back as private-use glyph substitutions keyed by a per-chapter cipher seed,
and the page wraps them in an anti-copy layer (per-account watermark, copy and
screenshot enforcement). Reversing that is not something this source does, so
it is a disabled stub.
"""

from lncrawl.core.crawler import Crawler


class CherryMistCrawler(Crawler):
    base_url = ["https://cherrymist.cafe/"]
    language = "en"
    is_disabled = True
    disable_reason = "Chapter bodies are glyph-ciphered (private-use codepoints, per-chapter seed) behind an anti-copy watermark layer; plain API text not available"
