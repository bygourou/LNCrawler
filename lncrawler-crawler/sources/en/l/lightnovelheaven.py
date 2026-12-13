import logging
from typing import Any, cast
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)
search_url = (
    "https://lightnovelheaven.com/?s=%s&post_type=wp-manga&author=&artist=&release="
)

_STATUSES = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "on hold": NovelStatus.hiatus,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.hiatus,
    "canceled": NovelStatus.hiatus,
    "cancelled": NovelStatus.hiatus,
}


class LightNovelHeaven(Crawler):
    base_url = "https://lightnovelheaven.com/"

    def search_novel(self, query: str) -> list[SearchResult]:
        query = quote_plus(query.lower())
        soup = self.get_soup(search_url % query)

        results: list[SearchResult] = []
        for tab in soup.select(".c-tabs-item__content"):
            a = cast(Tag, tab.select_one(".post-title a"))
            latest = cast(Tag, tab.select_one(".latest-chap a")).text
            votes = cast(Tag, tab.select_one(".rating .total_votes")).text
            results.append(
                SearchResult(
                    title=a.text.strip(),
                    url=self.absolute_url(a["href"]),
                    info=f"{latest} | Rating: {votes}",
                    cover=self.image_url(tab.select_one("img")),
                )
            )

        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        page = 1
        while len(results) < offset + limit:
            soup = self.get_soup(
                f"{self.home_url}?s=&post_type=wp-manga&m_orderby=views&paged={page}"
            )
            items = soup.select(".c-tabs-item__content")
            if not items:
                break
            for item in items:
                a = item.select_one(".post-title a")
                if not a:
                    continue
                results.append(
                    SearchResult(title=a.text.strip(), url=self.absolute_url(a["href"]))
                )
            page += 1
            if page > 40:
                break
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        logger.debug("Visiting %s", self.novel_url)
        soup = cast(Tag, self.get_soup(self.novel_url))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

        self.novel_title = " ".join(
            [
                str(x)
                for x in cast(Tag, soup.select_one(".post-title h1")).contents
                if not getattr(x, "name", None)
            ]
        ).strip()
        logger.info("Novel title: %s", self.novel_title)

        probable_img = soup.select_one(".summary_image img")
        if probable_img:
            self.novel_cover = self.absolute_url(probable_img["data-src"])
        logger.info("Novel cover: %s", self.novel_cover)

        author = soup.select(".author-content a")
        if len(author) == 2:
            self.novel_author = author[0].text + " (" + author[1].text + ")"
        else:
            self.novel_author = author[0].text
        logger.info("Novel author: %s", self.novel_author)

        self.novel_tags = [tag.text.strip() for tag in soup.select(".genres-content a")]
        logger.info("Novel tags: %s", self.novel_tags)
        self.is_adult = any(tag.lower() == "adult" for tag in self.novel_tags)

        details: dict[str, Any] = {}
        for item in soup.select(".post-content_item"):
            heading = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            if heading and content:
                details[heading.get_text(" ", strip=True).lower()] = content.get_text(
                    " ", strip=True
                )

        alternative = details.get("alternative", "")
        if alternative and alternative.lower() != "n/a":
            self.alternative_titles = [alternative]
        novel_type = details.get("type", "")
        if novel_type:
            self.novel_edition = novel_type.split("(")[0].strip()
        status = details.get("status", "")
        if status:
            self.status = _STATUSES.get(status.lower(), NovelStatus.unknown)

        synopsis = soup.select_one(".summary__content")
        if synopsis:
            for h3 in synopsis.select("h3"):
                h3.extract()
            self.novel_synopsis = self.cleaner.extract_contents(synopsis)
        logger.info("Novel synopsis: %s", self.novel_synopsis)

        self.novel_id = cast(Tag, soup.select_one("#manga-chapters-holder"))["data-id"]
        logger.info("Novel id: %s", self.novel_id)

        response = self.submit_form(self.novel_url.strip("/") + "/ajax/chapters")
        soup = self.make_soup(response)
        for a in reversed(soup.select(".wp-manga-chapter a")):
            chap_id = len(self.chapters) + 1
            self.chapters.append(
                Chapter(
                    id=chap_id, title=a.text.strip(), url=self.absolute_url(a["href"])
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        contents = soup.select(".reading-content p")
        return "".join([str(p) for p in contents])
