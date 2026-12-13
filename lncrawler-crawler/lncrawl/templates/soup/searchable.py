from abc import abstractmethod
from collections.abc import Generator, Iterable

from bs4 import Tag

from lncrawl.models import SearchResult
from lncrawl.templates.soup.general import GeneralSoupTemplate


class SearchableSoupTemplate(GeneralSoupTemplate):
    def search_novel(self, query: str) -> list[SearchResult]:
        tags = self.select_search_items(query)
        return list(self.process_search_results(tags))

    def process_search_results(self, tags: Iterable[Tag]) -> Generator[SearchResult]:
        """Process novel item tag and generates search results"""
        count = 0
        for tag in tags:
            if not isinstance(tag, Tag):
                continue
            yield self.parse_search_item(tag)
            count += 1
            if count == 10:
                break

    @abstractmethod
    def select_search_items(self, query: str) -> Iterable[Tag]:
        """Select novel items found on the search page by the query"""
        raise NotImplementedError()

    @abstractmethod
    def parse_search_item(self, tag: Tag) -> SearchResult:
        """Parse a tag and return single search result"""
        raise NotImplementedError()
