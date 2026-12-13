from collections.abc import Generator, Iterable

from bs4 import Tag

from lncrawl.models import Chapter
from lncrawl.templates.browser.general import GeneralBrowserTemplate
from lncrawl.templates.soup.chapter_only import ChapterOnlySoupTemplate


class ChapterOnlyBrowserTemplate(GeneralBrowserTemplate, ChapterOnlySoupTemplate):
    """Attempts to crawl using the native backend first, if failed use the browser."""

    def parse_chapter_list_in_browser(self) -> Iterable[Chapter]:
        chap_id = 0
        for tag in self.select_chapter_tags_in_browser():
            if not isinstance(tag, Tag):
                continue
            chap_id += 1
            yield self.parse_chapter_item(tag, chap_id)

    def select_chapter_tags_in_browser(self) -> Generator[Tag]:
        """Select chapter list item tags from the browser"""
        yield from self.select_chapter_tags(self.browser.soup)
