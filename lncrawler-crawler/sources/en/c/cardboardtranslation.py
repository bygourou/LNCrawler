"""www.cardboardtranslation.com (Cardboard Translation) — English, Blogger.

One label per novel (genre labels excluded). Chapter bodies come
from the feed JSON content, so no per-post page fetch: the label feed is read
as ``posts/default`` (which carries ``content``) instead of ``posts/summary``.

Novel metadata comes from the novel's intro post, titled as the label or as
"(Part N) <label>": "Judul Alternative", "Synopsis", "Author", "Serialization"
and an optional "Genre:" line. That post is fetched once per novel. It is a
landing page, not a chapter, so it is dropped from the chapter list.
"""

import html
import re
from collections.abc import Sequence
from typing import Any, ClassVar

from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus, Volume
from lncrawl.templates.blogger import BloggerLabelTemplate

_GENRE_LABELS = {
    "10.0",
    "series",
    "english",
    "gender bender",
    "comedy",
    "romance",
    "school life",
    "drama",
    "action",
    "yuri",
    "adventure",
}
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_STOP = re.compile(r"^(Year|Author|Artist|Serialization|>>)", re.IGNORECASE)
_PART_RE = re.compile(r"^\s*\(part \d+\)\s*", re.IGNORECASE)
_VOL_RE = re.compile(r"^\[Vol\. (\d+)\]\s*")
# First block of a body, to spot a "[Vol. N] Chapter ..." line the <h1> would repeat.
_FIRST_BLOCK_RE = re.compile(
    r"\s*<(?P<tag>p|h[1-6]|div|strong|b|em|i|span|center)(?:\s[^>]*)?>(?P<inner>.*?)</(?P=tag)\s*>",
    re.DOTALL | re.IGNORECASE,
)


def _norm(text: str) -> str:
    # Alphanumerics only, so "Won't" and "Wont" compare equal.
    return re.sub(r"[^a-z0-9]", "", text.lower())


class CardboardTranslationCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.cardboardtranslation.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | _GENRE_LABELS

    def initialize(self) -> None:
        super().initialize()
        self._bodies: dict[str, str] = {}
        self._titles: dict[str, str] = {}

    def get_json(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> Any:
        # The chapter list (base read_novel_info) -> Any -> Any asks the summary feed; the
        # full feed returns the same entries plus each post's body.
        data = super().get_json(
            url.replace("/posts/summary/", "/posts/default/", 1)
            if isinstance(url, str)
            else url,
            *args,
            **kwargs,
        )
        for e in (data.get("feed") or {}).get("entry") or []:
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                None,
            )
            if link:
                self._bodies[link] = e.get("content", {}).get("$t", "")
                self._titles[link] = e.get("title", {}).get("$t", "")
        return data

    def _landing_link(self, label: str) -> str | None:
        """The label's intro post: its title is the label, or "(Part N)" + the label."""
        want = _norm(label)
        return next(
            (u for u, t in self._titles.items() if _norm(_PART_RE.sub("", t)) == want),
            None,
        )

    def read_novel_info(self) -> None:
        super().read_novel_info()
        landing = self._landing_link(self.novel_label())
        self.chapters = [c for c in self.chapters if c.url != landing]
        for i, c in enumerate(self.chapters, 1):
            c.id = i
        # "[Vol. N] Chapter ..." titles -> Volume N; untagged chapters keep the previous volume.
        vols: dict[int, Volume] = {}
        volume = None  # no [Vol. N] tag seen yet
        for c in self.chapters:
            m = _VOL_RE.match(c.title or "")
            if m:
                volume = int(m.group(1))
                rest = c.title[m.end() :]
                # A bare "[Vol. N]" title keeps its original text rather than going blank.
                if rest.strip():
                    c.title = rest
            # Untagged posts before the first tagged one go to volume 1;
            # later untagged posts keep the volume of the previous tagged post.
            if volume is None:
                c.volume = 1
            else:
                c.volume = volume
            vols.setdefault(c.volume, Volume(id=c.volume))
        self.volumes = [vols[k] for k in sorted(vols)]

    def parse_novel_extras(self, label: str) -> None:
        link = self._landing_link(label)
        if link is None:
            return
        soup = self.get_soup(link)
        body = soup.select_one("div.post-body")
        if body is None:
            return
        lines = [
            s
            for s in (x.strip() for x in body.get_text("\n", strip=True).split("\n"))
            if s
        ]

        img = body.find("img")
        if img:
            self.novel_cover = self.image_url(img)

        def value(key: str) -> str:
            for i, l in enumerate(lines):
                if l.lower() == key.lower() and i + 1 < len(lines):
                    return lines[i + 1]
            return ""

        self.novel_author = value("Author")
        alt = value("Judul Alternative")
        if alt:
            self.alternative_titles = [alt]
        status = _STATUS.get((value("Serialization") or value("Status")).lower())
        if status:
            self.status = status

        for i, l in enumerate(lines):
            if l.lower().startswith("synopsis"):
                # The text on the "Synopsis" line is a title or a shared header: not synopsis.
                syn: list[Any] = []
                for m in lines[i + 1 :]:
                    if _STOP.match(m):
                        break
                    syn.append(m)
                self.novel_synopsis = "\n".join(syn)
                break

        genres = value("Genre") or value("Genres")
        self.novel_tags = [t.strip() for t in genres.split(",") if t.strip()]

    def download_chapter_body(self, chapter: Chapter) -> str:
        body = self.make_soup(self._bodies.get(chapter.url, "")).body
        if body is None:
            return ""
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LockedChapter(f"Locked chapter (early access): {chapter.url}")
        html_body = self.cleaner.extract_contents(body)
        # The first line is "[Vol. N] Chapter ...", a repeat of the title. Drop it here:
        # the downloader only drops a first line that equals the stripped title.
        m = _FIRST_BLOCK_RE.match(html_body)
        if m and not re.search(r"<img\b", m.group("inner"), re.IGNORECASE):
            text = html.unescape(re.sub(r"<[^>]+>", "", m.group("inner")))
            rest = html_body[m.end() :]
            if _VOL_RE.match(text.strip()) and rest.strip():
                return rest
        return html_body
