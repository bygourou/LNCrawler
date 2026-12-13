"""thenightwithoutthedawn.blogspot.com (The Night Without the Dawn): English
translations of Chinese web novels, Blogger.

One label = one novel. The site has no novel pages, so the catalog is the label
list and each title is the common prefix of the novel's post titles. No
metadata is shown on the site, so none is set.
"""

from typing import ClassVar

from lncrawl.templates.blogger import BloggerLabelTemplate


class TheNightWithoutTheDawnCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = [
        "https://thenightwithoutthedawn.blogspot.com/"
    ]
    language = "en"
