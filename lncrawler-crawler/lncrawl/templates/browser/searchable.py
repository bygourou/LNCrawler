from abc import abstractmethod
from collections.abc import Generator, Iterable

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import FallbackToBrowser
from lncrawl.models import SearchResult
from lncrawl.templates.browser.general import GeneralBrowserTemplate
from lncrawl.templates.soup.searchable import SearchableSoupTemplate


class SearchableBrowserTemplate(GeneralBrowserTemplate, SearchableSoupTemplate):
    """Attempts to crawl using the native backend first, if failed use the browser."""

    def search_novel_in_soup(self, query: str) -> list[SearchResult]:
        tags = self.select_search_items(query)
        return list(self.process_search_results(tags))

    def search_novel_in_browser(self, query: str) -> list[SearchResult]:
        tags = self.select_search_items_in_browser(query)
        return list(self.process_search_results_in_browser(tags))

    def process_search_results_in_browser(
        self, tags: Iterable[Tag]
    ) -> Generator[SearchResult]:
        """Process novel item tag and generates search results from the browser"""
        count = 0
        for tag in tags:
            if not isinstance(tag, Tag):
                continue
            count += 1
            if count == 10:
                break
            yield self.parse_search_item_in_browser(tag)

    @abstractmethod
    def select_search_items(self, query: str | BeautifulSoup) -> Iterable[Tag]:
        raise FallbackToBrowser()

    def select_search_items_in_browser(
        self, query: str | BeautifulSoup
    ) -> Iterable[Tag]:
        """Select novel items found by the query using the browser"""
        yield from self.select_search_items(self.browser.soup)

    def parse_search_item_in_browser(self, tag: Tag) -> SearchResult:
        """Parse a tag and return single search result"""
        return self.parse_search_item(tag)
