# -*- coding: utf-8 -*-
"""Demon Lord Translations (demonlordtl.com).

English translation group of Chinese web novels, WordPress MangaStream theme.
Novels are listed at /series/ (browsed by popularity); chapters are listed in
.eplister as "Chapter N". The title line under the heading is the original
Chinese title. A membership plugin is installed but no gated chapter was seen.
"""
from lncrawl.templates.mangastream_tl import MangaStreamTLTemplate


class DemonLordTL(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://demonlordtl.com/"]
    language = "en"
