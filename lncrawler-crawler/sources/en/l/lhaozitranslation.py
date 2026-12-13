"""Lhaozi Translation (lhaozitranslation.com) - English web novels (fantasy, romance, ...).

Stock Fictioneer site (``/story/<slug>/``, catalog ``/stories/``), behind the
hcdn passive JS challenge (PassiveChallengeMixin passes it in a headless browser,
no clicks).

Paywall is per novel. Some novels are fully free, others are members-only from
some chapter on (checked by sampling chapters of 28 novels: 16 of them at
least 80 percent free, others 5 to 30 percent free). The chapter list does not
mark locked chapters, so each body is checked: a chapter whose body reads
"Premium Content ... locked and exclusive to members" raises LNException
(as beautybrute does), so it is reported as a failed chapter, not saved as text.
Locked chapters therefore show up as failed in the output; they cannot be
known before the body request without one extra request per chapter.

Metadata: the blurb starts with credit lines (``Translated by:``, ``Edited by:``,
``Proofread by:``, or a ``.lt-info`` block with ``Raw Title:`` / ``Author:`` /
``Translator:``). They become translators, editors, alternative titles and the
real author; they are not left in the synopsis. The story-page author link is
the translation account, so it is not used as the author.
"""

import html
import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.fictioneer import _STATUS, FictioneerTemplate

_LOCKED_BODY = re.compile(r"locked\s+and\s+exclusive", re.IGNORECASE)
_CREDIT = re.compile(
    r"^(translated by|translator|edited by|editor|proofread by|proofreader|"
    r"author|raw title|original title)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_COUNTS = re.compile(r"^(total chapters|translated chapters)\s*:", re.IGNORECASE)
_TRANSLATOR_LABELS = {"translated by", "translator"}
_EDITOR_LABELS = {"edited by", "editor", "proofread by", "proofreader"}
_ADULT_TAGS = {"adult", "smut", "18+"}


class LhaoziTranslationCrawler(PassiveChallengeMixin, FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://lhaozitranslation.com/"]
    language = "en"
    stories_path = "stories/"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_author = ""
        self.translators = []
        self.editors = []
        self.alternative_titles = []
        self._parse_credits()
        self._parse_status_row()
        # '#freenovels'-style marketing tags are not genres or tags of the story
        self.novel_tags = [t for t in self.novel_tags if not t.startswith("#")]
        if any(t.lower() in _ADULT_TAGS for t in self.novel_tags):
            self.is_adult = True

    def _parse_credits(self) -> None:
        raw = getattr(self, "summary_html", "") or ""
        if not raw:
            return
        sec = BeautifulSoup(raw, "lxml").select_one("section") or BeautifulSoup(
            raw, "lxml"
        )
        paragraphs: list[Any] = []
        for el in sec.find_all(["p", "div"]):
            if el.find(["p", "div"]) is not None:
                continue  # container; its leaf children are handled
            if any(c.startswith("lt-status") for c in (el.get("class") or [])):
                continue
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if not text or _COUNTS.match(text):
                continue
            m = _CREDIT.match(text)
            if not m:
                paragraphs.append(text)
                continue
            label, value = m.group(1).lower(), m.group(2).strip()
            if not value:
                continue
            if label in _TRANSLATOR_LABELS:
                self.translators.append(value)
            elif label in _EDITOR_LABELS:
                self.editors.append(value)
            elif label == "author":
                self.novel_author = value
            else:  # raw / original title
                self.alternative_titles.append(value)
        self.translators = list(dict.fromkeys(self.translators))
        self.editors = list(dict.fromkeys(self.editors))
        self.novel_synopsis = "\n".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)

    def _parse_status_row(self) -> None:
        raw = getattr(self, "summary_html", "") or ""
        m = re.search(r'class="lt-status[^"]*"[^>]*>\s*([^<]+?)\s*<', raw)
        if m and getattr(self, "status", NovelStatus.unknown) == NovelStatus.unknown:
            self.status = _STATUS.get(m.group(1).strip().lower(), NovelStatus.unknown)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_BODY.search(body.get_text(" ", strip=True)[:400]):
            raise LockedChapter(f"Locked (members-only) chapter: {chapter.url}")
        # site credit stamp, inserted inline in the paragraphs (span.lt-wm)
        for mark in body.select("span.lt-wm"):
            mark.decompose()
        return self.cleaner.extract_contents(body)
