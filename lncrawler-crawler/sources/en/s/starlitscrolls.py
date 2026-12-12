"""starlitscrolls.com (Starlit Scrolls) — English translations, Blogger.

One label = one novel ("AEM - Chapter N"). Catalog, novel page, early-access
(Ko-fi) skipping and chapter bodies are shared in
``lncrawl.templates.blogger.BloggerKofiTemplate``. The site shows no author,
translator or tags, so none are set.
"""

from typing import ClassVar

from lncrawl.templates.blogger import BloggerKofiTemplate


class StarlitScrollsCrawler(BloggerKofiTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.starlitscrolls.com/"]
    language = "en"
