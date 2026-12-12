import time
from collections.abc import Generator
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult
from lncrawl.templates.browser.chapter_only import ChapterOnlyBrowserTemplate
from lncrawl.templates.browser.searchable import SearchableBrowserTemplate


class NovelMTLTemplate(SearchableBrowserTemplate, ChapterOnlyBrowserTemplate):
    is_template = True
    cur_time: int = 0

    def initialize(self) -> None:
        self.cur_time = int(1000 * time.time())
        self.init_executor(ratelimit=1.4)

    def select_search_items(self, query: str | BeautifulSoup) -> Generator[Tag]:
        soup = self.get_soup(f"{self.home_url}search.html")
        form = soup.select_one('.search-container form[method="post"]')
        if not isinstance(form, Tag):
            raise LNException("No search form")

        action_url = self.absolute_url(form["action"])
        payload: dict[str, Any] = {
            str(i["name"]): str(i["value"]) for i in form.select("input")
        }
        payload["keyboard"] = query
        response = self.submit_form(action_url, payload)

        soup = self.make_soup(response)
        yield from soup.select("ul.novel-list .novel-item a")

    def parse_search_item(self, tag: Tag) -> SearchResult:
        title_tag = tag.select_one(".novel-title")
        assert title_tag is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        title = title_tag.text.strip()
        return SearchResult(
            title=title,
            url=self.absolute_url(tag["href"]),
            info=" | ".join([x.text.strip() for x in tag.select(".novel-stats")]),
            cover=self.image_url(
                tag.select_one(".novel-cover img") or tag.select_one("img")
            ),
        )

    def parse_title(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".novel-info .novel-title")
        assert tag  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return tag.text.strip()

    def parse_cover(self, soup: BeautifulSoup) -> str | None:
        tag = soup.select_one("#novel figure.cover img")
        assert tag  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if tag.has_attr("data-src"):
            return self.absolute_url(tag["data-src"])
        elif tag.has_attr("src"):
            return self.absolute_url(tag["src"])
        return None

    def parse_authors(self, soup: BeautifulSoup) -> Generator[str]:
        for a in soup.select('.novel-info .author span[itemprop="author"]'):
            yield a.text.strip()

    def parse_genres(self, soup: BeautifulSoup) -> Generator[str]:
        for a in soup.select(".categories a"):
            yield a.text.strip()

    def parse_summary(self, soup: BeautifulSoup) -> str:
        summary = soup.select_one(".summary .content")
        assert summary is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return self.cleaner.extract_contents(summary)

    def select_chapter_tags(self, soup: BeautifulSoup) -> Generator[Tag]:
        tag = soup.select("#chapters .pagination li a")
        if tag:
            last_page = tag[-1]["href"]
            last_page_qs = parse_qs(urlparse(str(last_page)).query)
            max_page = int(last_page_qs["page"][0])
            wjm = last_page_qs["wjm"][0]

            calls = []
            for i in range(max_page + 1):
                payload = {
                    "page": i,
                    "wjm": wjm,
                    "_": self.cur_time,
                    "X-Requested-With": "XMLHttpRequest",
                }
                url = f"{self.home_url}e/extend/fy.php?{urlencode(payload)}"
                calls.append((self.get_soup, url))

            for page_soup in self.resolve_bounded(calls):
                yield from page_soup.select("ul.chapter-list li a")
        else:
            yield from soup.select("ul.chapter-list li a")

    def parse_chapter_item(self, tag: Tag, id: int) -> Chapter:
        title_tag = tag.select_one(".chapter-title")
        assert title_tag is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return Chapter(
            id=id,
            url=self.absolute_url(tag["href"]),
            title=title_tag.text.strip(),
        )

    def select_chapter_body(self, soup: BeautifulSoup) -> Tag:
        body = soup.select_one(".chapter-content")
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return body
