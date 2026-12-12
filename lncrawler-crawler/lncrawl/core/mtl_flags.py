"""Deterministic MTL flags of a novel's chapters.

No model, no stored verdict: these are cheap, explainable signals computed on the chapters a
caller already has in hand (`verify` and the triage script), and shown in their output.
A flag never deletes anything on its own — the per-site decision and a site's own novel
label do that.

Three flags per chapter:
- ``disclosure``: the site's own text says it is machine translated (the merged
  ``_MTL_DISCLOSURE_RE`` plus the same claim in the other catalogue languages);
- ``cjk_residue``: CJK characters left in a chapter whose novel is not zh/ja/ko (a translated
  chapter that still carries the original text);
- ``llm_leftover``: a chat-LLM's own phrasing ("as an AI", "here is the translation").

A site is *flagged* when any chapter shows a disclosure, or when at least a fifth of the
checked chapters show residue or leftovers (one chapter counts once, whatever it shows); that
is a report line, not an action.

Two regexes, and the difference is the whole point:

- ``DISCLOSURE_RE`` is a **novel-level verdict**: the site's own text says this novel is
  machine translated. It is copied verbatim from `templates/wpcom_html.py` (the widest of the
  three identical copies), and that template, the two sources that import it, and the v2
  adapter all share this one copy. It may sit next to a source's own per-novel label only
  because deletion follows it, so it stays narrow.
- ``FLAG_DISCLOSURE_RE`` is the **flag** set: that disclosure, the same claim in
  the catalogue's other languages, and the bare acronym behind the same guards. Only
  `chapter_flags` reads it. A flag is evidence in a report: "the previous translator dropped
  it; read the MTL on Wuxiaworld" and "this MTL is better than the official one" are mentions,
  and convicting a novel on one would delete a good novel.
"""

import re
from collections.abc import Iterable

# The guards the regex already carried: a plural noun after the acronym
# ("MTL readers") is a mention, and a bare acronym is disclosure only where it is not compared
# or negated ("not an MTL", "better than MTL", "no MTL here").
_MTAIL = r"(?!\s+(?:fans?|readers?|lovers?)\b)"
_NEGATED = r"(?<!not )(?<!no )(?<!than )(?<!unlike )(?<!without )(?<!an )"

# The merged disclosure regex, verbatim from `templates/wpcom_html.py`: the acronym as the end
# of a disclosure phrase ("this is an MTL", "this was a high-quality MTL", "it will be an
# edited-MTL"). A comparison ("better than MTL"), a negation ("not an MTL", "no MTL") and the
# naked acronym on its own ("MTL version here") do not match: this is a novel-level verdict,
# and deletion follows it.
DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    + _MTAIL
    + r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)

# The flag set: the disclosure above, the bare acronym behind the same guards,
# and the same claim in the other catalogue languages. Evidence only — `chapter_flags` is its
# single reader, and no deletion ever follows from it.
FLAG_DISCLOSURE_RE = re.compile(
    DISCLOSURE_RE.pattern
    + r"|"
    + _NEGATED
    + r"\bMTL\b"
    + _MTAIL
    + r"|机翻|機翻|機械翻訳|dịch máy|traducción automática|traduction automatique",
    re.IGNORECASE,
)
LLM_LEFTOVERS = re.compile(
    r"here is the translation|as an ai\b|translated text:|i cannot translate|note: this translation",
    re.IGNORECASE,
)
# Han, Hiragana, Katakana and Hangul: what a translated-but-not-cleaned chapter keeps.
_CJK = re.compile("[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
_LANGUAGES_WITH_CJK = ("zh", "ja", "ko")
# `cjk_residue` fires at 1 % of the chapter's letters; a site is flagged at 20 % of chapters.
CJK_RESIDUE_SHARE = 0.01
FLAGGED_CHAPTER_SHARE = 0.20


def _letters(text: str) -> int:
    return sum(1 for char in text if char.isalpha())


def chapter_flags(body: str | None, language: str | None = None) -> set[str]:
    """The flags of one chapter body: a subset of ``{'disclosure', 'cjk_residue', 'llm_leftover'}``."""
    text = str(body or "")
    flags: set[str] = set()
    if FLAG_DISCLOSURE_RE.search(text):
        flags.add("disclosure")
    if LLM_LEFTOVERS.search(text):
        flags.add("llm_leftover")
    if (language or "") not in _LANGUAGES_WITH_CJK:
        letters = _letters(text)
        if letters and len(_CJK.findall(text)) >= CJK_RESIDUE_SHARE * letters:
            flags.add("cjk_residue")
    return flags


def flags_report(
    bodies: Iterable[str | None], language: str | None = None
) -> dict[str, int]:
    """``{'chapters': n, 'cjk_residue': n, 'llm_leftover': n, 'disclosure': n}``.

    ``residue_or_leftover`` is the union the threshold is about: a chapter showing both is
    still one chapter. The four keys above are the report dict; the fifth is what
    makes the ratio checkable without the bodies again.
    """
    report = {
        "chapters": 0,
        "cjk_residue": 0,
        "llm_leftover": 0,
        "disclosure": 0,
        "residue_or_leftover": 0,
    }
    for body in bodies:
        report["chapters"] += 1
        flags = chapter_flags(body, language)
        for flag in flags:
            report[flag] += 1
        if "cjk_residue" in flags or "llm_leftover" in flags:
            report["residue_or_leftover"] += 1
    return report


def flagged(report: dict[str, int]) -> bool:
    """Whether a report flags the site: a disclosure anywhere, or a fifth of the chapters."""
    if not report.get("chapters"):
        return False
    if report.get("disclosure"):
        return True
    return (
        report.get("residue_or_leftover", 0)
        >= FLAGGED_CHAPTER_SHARE * report["chapters"]
    )
