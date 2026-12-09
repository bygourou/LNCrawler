# -*- coding: utf-8 -*-
"""Inner Child Reads (inner-child-reads.com). Disabled stub; see disable_reason."""

from lncrawl.core.crawler import Crawler


class InnerChildReadsCrawler(Crawler):
    base_url = [
        "https://inner-child-reads.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Chapter bodies are obfuscated: every paragraph in the .post-content block is private-use glyphs (U+E000 to U+F8FF, zero ASCII letters) with no readable text, on plain chapters as well as extras, so the translation cannot be read without a glyph map. Tested with curl_cffi on genius-mechanic chapters 99, 200, 353-2 and a-lunatic-says-he-loves-me chapter 1 and extra-3. The WordPress posts REST endpoint returns 404, so the chapter list comes from the novel page."
    )
