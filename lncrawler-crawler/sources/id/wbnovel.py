import logging  # noqa: I001 -- see code
from typing import Any, cast

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult
from bs4 import Tag

logger = logging.getLogger(__name__)
search_url = "https://wbnovel.com/?s=%s&post_type=wp-manga&author=&artist=&release="


class WBNovelCrawler(Crawler):
    base_url = "https://wbnovel.com/"

    def search_novel(self, query: str) -> list[SearchResult]:
        query = query.lower().replace(" ", "+")
        soup = self.get_soup(search_url % query)

        results: list[SearchResult] = []
        for tab in soup.select(".c-tabs-item__content")[:20]:
            a = cast(Tag, tab.select_one(".post-title h3 a"))
            latest = cast(Tag, tab.select_one(".latest-chap .chapter a")).text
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
            url = "https://wbnovel.com/?m_orderby=views"
            if page > 1:
                url = f"https://wbnovel.com/page/{page}/?m_orderby=views"
            soup = self.get_soup(url)
            items = soup.select(".page-item-detail")
            if not items:
                break
            for item in items:
                a = item.select_one(".post-title h3 a")
                if not a:
                    continue
                results.append(
                    SearchResult(
                        title=a.get_text(strip=True),
                        url=self.absolute_url(a["href"]),
                    )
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
                for x in cast(
                    Tag, soup.select_one(".post-title h1, .post-title h3")
                ).contents
                if not isinstance(x, Tag)
            ]
        ).strip()
        logger.info("Novel title: %s", self.novel_title)

        possible_image = soup.select_one(".summary_image img")
        if possible_image:
            self.novel_cover = self.absolute_url(possible_image["src"])
        logger.info("Novel cover: %s", self.novel_cover)

        author = cast(Tag, soup.find("div", {"class": "author-content"})).find_all("a")
        if len(author) == 2:
            self.novel_author = author[0].text + " (" + author[1].text + ")"
        else:
            self.novel_author = ", ".join(a.text.strip() for a in author)
        logger.info("Novel author: %s", self.novel_author)

        # Summary rows: "Alternative", "Genre(s)", "Tag(s)", "Type", "Status".
        info: dict[str, Any] = {}
        for item in soup.select(".post-content_item"):
            heading = item.select_one(".summary-heading")
            value = item.select_one(".summary-content")
            if heading and value:
                key = heading.get_text(strip=True).lower()
                info[key] = value.get_text(" ", strip=True)

        alt = info.get("alternative", "")
        if alt.lower() not in ("", "updating"):
            self.alternative_titles = [x.strip() for x in alt.split(",") if x.strip()]

        status = info.get("status", "").lower()
        if status == "ongoing":
            self.status = NovelStatus.ongoing
        elif status == "completed":
            self.status = NovelStatus.completed

        if "web novel" in info.get("type", "").lower():
            self.novel_edition = "Web Novel"

        tags: list[Any] = []
        for key in ("genre(s)", "tag(s)"):
            for tag in info.get(key, "").split(","):
                tag = tag.strip()
                if tag and tag.lower() != "ongoing" and tag not in tags:
                    tags.append(tag)
        self.novel_tags = tags

        synopsis_tag = soup.select_one(".summary__content") or soup.select_one(
            "div.summary__content"
        )
        if synopsis_tag:
            self.novel_synopsis = self.cleaner.extract_contents(synopsis_tag)
        logger.info("Novel synopsis: %s", self.novel_synopsis)

        content_area = cast(Tag, soup.select_one(" .page-content-listing"))

        for span in content_area.find_all("span"):
            span.extract()

        chapters = content_area.select("ul.main li.wp-manga-chapter a")

        chapters.reverse()

        for a in chapters:
            chap_id = len(self.chapters) + 1
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    url=self.absolute_url(a["href"]),
                    title=a.text.strip() or (f"Chapter {chap_id}"),
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])

        contents = cast(Tag, soup.select_one("div.text-left"))

        for img in contents.find_all("img"):
            if img.has_attr("data-lazy-src"):
                src_url = str(img["data-lazy-src"])
                parent = img.parent
                if parent is None:
                    continue
                img.extract()
                parent.append(soup.new_tag("img", src=src_url))

        if contents.h3:
            contents.h3.extract()

        for codeblock in contents.find_all("div", {"class": "code-block"}):
            codeblock.extract()

        return str(contents)
