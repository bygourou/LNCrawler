# -*- coding: utf-8 -*-
"""readingruoye.blogspot.com (Ruoye's Reading Nook): English web novels, Blogger.

Disabled stub. One label = one novel. Each novel index page states
"English Translation: AI-assisted and edited" (checked live on the static
index pages), so the source is flagged has_mtl and not run.
"""

from lncrawl.templates.blogger import BloggerLabelTemplate


class ReadingRuoyeCrawler(BloggerLabelTemplate):
    base_url = ["https://readingruoye.blogspot.com/"]
    language = "en"
    is_disabled = True
    has_mtl = True
    disable_reason = (
        "Machine-translated (MTL) content — every novel index states AI-assisted and edited English, intentionally excluded"
    )
