"""Blume Verse (blume-verse.com).

English site, WordPress MangaStream theme (ts- theme, Family B markup): novels
at /series/<slug>/, chapter list in .eplister, body in .entry-content. Genres
are /genre/ links of the info block; the site has no writer or translator
credit. Coin-locked chapters (img[alt=Locked]) are skipped and counted by the
shared base.
"""

from typing import ClassVar

from lncrawl.templates.mangastream import MangaStreamTLTemplate


class BlumeVerseCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://blume-verse.com/"]
    language = "en"
