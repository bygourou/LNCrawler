"""Chapter numbers and kinds, parsed from a chapter title.

One shared parser for the whole catalogue: the crawler's compatibility adapter,
the structural upgrade and `verify` all read the reader-facing number from here
instead of the ~99 per-source regexes under `sources/`.

Two separate results:
- **kind**: prologue, epilogue, side story, illustration or notice, from a per-language
  marker table. A marker only matches as the title's prefix, so "Prologue: the storm" is a
  prologue while "Noticeable" is not a notice.
- **number**: the number the site shows, when the title says it unambiguously — Arabic
  numerals, decimals, Roman numerals and CJK numerals, "Vol 3 Ch 4" (the chapter number
  wins), "Part 2", and "Extra 7" (a side chapter numbered 7). A title that does not state a
  number, or states several that no marker disambiguates, gets none: the reader then sees the
  position, which is what happens today.

A wrong number is worse than none — `number_source = parsed` claims the value is the site's
and it is what the reader sees — so the parser prefers a miss: a Roman numeral must be a
valid numeral *and* written in capitals ("Chapter Liv" is a name), and a number the title
writes ambiguously (a decimal comma next to a thousands separator) is dropped.

The volume context (a source that numbers "Chapter 3" inside every volume) is not
here: `parse_title` sees one title, and `ChapterRecord.number_in_volume` comes from a source
that has the volume in hand. Filling the reader-facing number from the volume context belongs
to the structural upgrade, which walks a source's whole TOC.

The marker table is data: a test asserts it covers every language of
`lncrawler_api/shared_constants.json`, and a title language that is not listed simply falls
back to trying all rows (a catalogue holds mixed languages anyway).
"""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

KIND_MAIN = "main"
KIND_SIDE = "side"
KIND_PROLOGUE = "prologue"
KIND_EPILOGUE = "epilogue"
KIND_ILLUSTRATION = "illustration"
KIND_NOTICE = "notice"
KINDS = (
    KIND_MAIN,
    KIND_SIDE,
    KIND_PROLOGUE,
    KIND_EPILOGUE,
    KIND_ILLUSTRATION,
    KIND_NOTICE,
)

# The values of the DB's `Chapter.number_source` SMALLINT; `site` is set by a
# source that reads the number from the site's API, never by this module.
NUMBER_SOURCE_NONE = "none"
NUMBER_SOURCE_PARSED = "parsed"
NUMBER_SOURCE_SITE = "site"

# Lowercase, NFKC-normalized first words that make a chapter something other than main.
# Keep the entries specific: a marker matches at the start of the title, so a short generic
# word ("art", "note") would swallow ordinary chapter titles.
MARKERS = {
    "en": {
        KIND_PROLOGUE: ("prologue", "prolog"),
        KIND_EPILOGUE: ("epilogue", "epilog"),
        KIND_SIDE: (
            "side story",
            "side stories",
            "extra",
            "extras",
            "omake",
            "bonus",
            "spin-off",
            "spinoff",
        ),
        KIND_ILLUSTRATION: ("illustration", "illustrations", "artwork", "gallery"),
        KIND_NOTICE: (
            "notice",
            "announcement",
            "announcements",
            "author's note",
            "author note",
            "a/n",
        ),
    },
    "fr": {
        KIND_PROLOGUE: ("prologue",),
        KIND_EPILOGUE: ("épilogue", "epilogue"),
        KIND_SIDE: ("histoire annexe", "hors-série", "extra", "bonus"),
        KIND_ILLUSTRATION: ("illustration", "illustrations"),
        KIND_NOTICE: ("annonce", "note de l’auteur", "note de l'auteur"),
    },
    "es": {
        KIND_PROLOGUE: ("prólogo", "prologo"),
        KIND_EPILOGUE: ("epílogo", "epilogo"),
        KIND_SIDE: ("historia secundaria", "extra", "extras", "bonus"),
        KIND_ILLUSTRATION: ("ilustración", "ilustracion", "ilustraciones"),
        KIND_NOTICE: ("aviso", "anuncio", "nota del autor"),
    },
    "de": {
        KIND_PROLOGUE: ("prolog",),
        KIND_EPILOGUE: ("epilog",),
        KIND_SIDE: ("nebengeschichte", "extra", "extras", "bonus"),
        KIND_ILLUSTRATION: ("illustration", "illustrationen"),
        KIND_NOTICE: ("ankündigung", "ankuendigung", "hinweis", "anmerkung des autors"),
    },
    "it": {
        KIND_PROLOGUE: ("prologo",),
        KIND_EPILOGUE: ("epilogo",),
        KIND_SIDE: ("storia secondaria", "extra", "bonus"),
        KIND_ILLUSTRATION: ("illustrazione", "illustrazioni"),
        KIND_NOTICE: ("avviso", "annuncio", "nota dell’autore", "nota dell'autore"),
    },
    "pt": {
        KIND_PROLOGUE: ("prólogo", "prologo"),
        KIND_EPILOGUE: ("epílogo", "epilogo"),
        KIND_SIDE: ("história secundária", "extra", "extras", "bônus"),
        KIND_ILLUSTRATION: ("ilustração", "ilustracao", "ilustrações"),
        KIND_NOTICE: ("aviso", "anúncio", "anuncio", "nota do autor"),
    },
    "ru": {
        KIND_PROLOGUE: ("пролог", "предисловие"),
        KIND_EPILOGUE: ("эпилог", "послесловие"),
        KIND_SIDE: ("дополнение", "экстра", "бонус", "побочная история"),
        KIND_ILLUSTRATION: ("иллюстрация", "иллюстрации"),
        KIND_NOTICE: ("объявление", "примечание автора"),
    },
    "ja": {
        KIND_PROLOGUE: ("プロローグ", "序章", "序話"),
        KIND_EPILOGUE: ("エピローグ", "終章", "終話"),
        KIND_SIDE: ("番外編", "番外", "外伝", "おまけ", "特別編"),
        KIND_ILLUSTRATION: ("挿絵", "イラスト"),
        KIND_NOTICE: ("お知らせ", "告知", "作者より", "あとがき"),
    },
    "ko": {
        KIND_PROLOGUE: ("프롤로그", "서장"),
        KIND_EPILOGUE: ("에필로그", "종장"),
        KIND_SIDE: ("외전", "번외", "특별편"),
        KIND_ILLUSTRATION: ("삽화", "일러스트"),
        KIND_NOTICE: ("공지", "안내", "작가의 말"),
    },
    "zh": {
        KIND_PROLOGUE: ("序章", "楔子", "序幕"),
        KIND_EPILOGUE: ("終章", "终章", "尾聲", "尾声", "後記", "后记"),
        KIND_SIDE: ("番外", "外傳", "外传", "特別篇", "特别篇"),
        KIND_ILLUSTRATION: ("插圖", "插图", "插畫", "插画"),
        KIND_NOTICE: ("公告", "通知", "作者的話", "作者的话"),
    },
    "id": {
        KIND_PROLOGUE: ("prolog",),
        KIND_EPILOGUE: ("epilog",),
        KIND_SIDE: ("cerita sampingan", "ekstra", "bonus"),
        KIND_ILLUSTRATION: ("ilustrasi",),
        KIND_NOTICE: ("pengumuman", "pemberitahuan", "catatan penulis"),
    },
    "vi": {
        KIND_PROLOGUE: ("mở đầu", "mo dau", "tiết tử"),
        KIND_EPILOGUE: ("kết thúc", "ket thuc", "phần kết", "phan ket"),
        KIND_SIDE: ("ngoại truyện", "ngoai truyen", "phụ chương", "phu chuong"),
        KIND_ILLUSTRATION: ("minh họa", "minh hoa", "hình minh họa"),
        KIND_NOTICE: ("thông báo", "thong bao", "lời tác giả"),
    },
    "tr": {
        KIND_PROLOGUE: ("önsöz", "onsuz"),
        KIND_EPILOGUE: ("sonsöz", "sonsuz"),
        KIND_SIDE: ("yan hikaye", "ekstra", "bonus"),
        KIND_ILLUSTRATION: ("illüstrasyon", "illustrasyon"),
        KIND_NOTICE: ("duyuru", "yazarın notu"),
    },
    "pl": {
        KIND_PROLOGUE: ("prolog",),
        KIND_EPILOGUE: ("epilog",),
        KIND_SIDE: ("historia poboczna", "dodatek", "bonus"),
        KIND_ILLUSTRATION: ("ilustracja", "ilustracje"),
        KIND_NOTICE: ("ogłoszenie", "ogloszenie", "nota autora"),
    },
    "nl": {
        KIND_PROLOGUE: ("proloog",),
        KIND_EPILOGUE: ("epiloog",),
        KIND_SIDE: ("extra", "bonus", "zijverhaal"),
        KIND_ILLUSTRATION: ("illustratie", "illustraties"),
        KIND_NOTICE: ("aankondiging", "mededeling", "noot van de auteur"),
    },
    "sv": {
        KIND_PROLOGUE: ("prolog",),
        KIND_EPILOGUE: ("epilog",),
        KIND_SIDE: ("sidohistoria", "extra", "bonus"),
        KIND_ILLUSTRATION: ("illustration", "illustrationer"),
        KIND_NOTICE: ("meddelande", "tillkännagivande", "författarens anmärkning"),
    },
    "da": {
        KIND_PROLOGUE: ("prolog",),
        KIND_EPILOGUE: ("epilog",),
        KIND_SIDE: ("sidehistorie", "ekstra", "bonus"),
        KIND_ILLUSTRATION: ("illustration", "illustrationer"),
        KIND_NOTICE: ("meddelelse", "bekendtgørelse", "forfatterens note"),
    },
    "ar": {
        KIND_PROLOGUE: ("مقدمة", "تمهيد"),
        KIND_EPILOGUE: ("خاتمة",),
        KIND_SIDE: ("قصة جانبية", "اضافية", "إضافية"),
        KIND_ILLUSTRATION: ("رسم توضيحي", "رسوم"),
        KIND_NOTICE: ("إعلان", "اعلان", "ملاحظة المؤلف"),
    },
    "hi": {
        KIND_PROLOGUE: ("प्रस्तावना", "प्राक्कथन"),
        KIND_EPILOGUE: ("उपसंहार",),
        KIND_SIDE: ("साइड स्टोरी", "अतिरिक्त", "बोनस"),
        KIND_ILLUSTRATION: ("चित्रण", "चित्र"),
        KIND_NOTICE: ("सूचना", "घोषणा", "लेखक का नोट"),
    },
    "th": {
        KIND_PROLOGUE: ("บทนำ", "บทเกริ่น"),
        KIND_EPILOGUE: ("บทส่งท้าย",),
        KIND_SIDE: ("ตอนพิเศษ", "เรื่องข้างเคียง", "โบนัส"),
        KIND_ILLUSTRATION: ("ภาพประกอบ",),
        KIND_NOTICE: ("ประกาศ", "แจ้งเตือน", "หมายเหตุผู้เขียน"),
    },
}


def _marker_index() -> dict[str, list[tuple[str, str]]]:
    """Markers grouped by their first character, longest first, so a lookup is cheap.

    The table has a couple of hundred entries and the structural upgrade parses millions of
    titles, so this is built once at import instead of on every title.

    Markers are indexed in the same NFKC form the title arrives in: Thai `ำ` (U+0E33)
    decomposes under NFKC, so a table entry written precomposed never matched its own title.
    """
    by_first: dict[str, list[tuple[str, str]]] = {}
    for row in MARKERS.values():
        for marker_kind, markers in row.items():
            for marker in markers:
                normal = unicodedata.normalize("NFKC", marker).lower()
                by_first.setdefault(normal[0], []).append((normal, marker_kind))
    for entries in by_first.values():
        entries.sort(key=lambda entry: -len(entry[0]))
    return by_first


_MARKER_INDEX = _marker_index()


@dataclass(frozen=True)
class ParsedTitle:
    """What a chapter title says about its number and its kind."""

    number: Decimal | None = None
    number_source: str = NUMBER_SOURCE_NONE
    kind: str = KIND_MAIN


# A number as titles write it: 12, 12.5, 12,5 (a comma is a decimal separator on many sites)
# and 1,000 (a thousands separator).
_NUMBER = r"\d+(?:[.,]\d+)?"
# A Roman numeral is a *word* boundary to a regex, so it must also be refused by hand: see
# `_roman`. The apostrophe is excluded so "Chapter I'm Back" is not chapter I.
_ROMAN = r"(?<![A-Za-z])[ivxlcdm]{1,8}(?![A-Za-z'\u2019])"
_ROMAN_STRICT = re.compile(r"^M{0,4}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$")
# Words that introduce a chapter number. "part" counts: "Part 2" is the second chapter of a
# run. The CJK/Thai/Arabic/Hindi words are here as well as in the shared_constants patterns.
_CHAPTER_WORDS = (
    r"chapter|chap|ch|chapitre|cap[ií]tulo|capitulo|cap|kapitel|kap|capitolo|kapitola"
    r"|rozdzia[łl]|rozdz|hoofdstuk|b[öo]l[üu]m|bab|ch[ưu][ơo]ng|глава|гл|часть"
    r"|الفصل|فصل|अध्याय|บทที่|episode|ep|part|ph[ầa]n|teil|parte"
)
_CHAPTER_RE = re.compile(
    rf"(?i)(?<![a-z])(?:{_CHAPTER_WORDS})\.?\s*[-–—:]?\s*[#№°]?\s*(?P<num>{_NUMBER}|{_ROMAN})"
)
# "第12章", "第十二章", "第 12 話"; 卷/巻 mark a volume, not a chapter, so they are left out.
_CJK_RE = re.compile(
    r"第\s*(?P<num>[0-9〇零一二三四五六七八九十百千万两]+)\s*[章话話回节節]"
)
# "12화", "제12화", "12話"
_KOREAN_RE = re.compile(r"[제第]?\s*(?P<num>\d+)\s*[화話话章]")
# A bare leading number, which is how most tables of contents write it: "12. Title",
# "12 - Title", "12: Title", "12 Title", "12" — but not "12Title".
_LEADING_RE = re.compile(rf"^\s*(?P<num>{_NUMBER})(?![0-9])(?:\s|[-:–—)|.]|$)")

_CJK_DIGITS = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CJK_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _decimal(text: str) -> Decimal | None:
    """``12`` / ``12.5`` / ``12,5`` / ``1,000`` as a Decimal, or None.

    A comma followed by exactly three digits is a thousands separator: chapter numbers have no
    thousandths, so ``12,345`` is twelve thousand three hundred and forty-five.
    """
    try:
        if "," in text:
            whole, _, fraction = text.partition(",")
            if len(fraction) == 3 and text.count(",") == 1:
                return Decimal(whole + fraction)
            return Decimal(text.replace(",", "."))
        return Decimal(text)
    except AttributeError, ArithmeticError:
        return None


def _roman(text: str) -> int | None:
    """A Roman numeral as an int, or None when it is not one (``MCMXCIX`` = 1999).

    Any word spelled with i/v/x/l/c/d/m passes the regex, so the value is validated here:
    a capitalised, well-formed numeral of at most 8 characters. Capitals are the point —
    "Chapter Liv", "Civil War" and "Mix-Up" become None instead of 54, 143 and 1009, which
    is the honest answer for a title that does not really state a number.
    """
    if len(text) > 1 and not text.isupper():
        return None
    text = text.upper()
    if not _ROMAN_STRICT.match(text):
        return None
    total = 0
    previous = 0
    for char in reversed(text.lower()):
        value = _ROMAN_VALUES[char]
        total += -value if value < previous else value
        previous = max(previous, value)
    return total or None


def _cjk_number(text: str) -> int | None:
    """A CJK numeral as an int (``十二`` = 12, ``一百零五`` = 105), or None."""
    total = section = number = 0
    for char in text:
        if char in _CJK_DIGITS:
            number = _CJK_DIGITS[char]
        elif char in _CJK_UNITS:
            unit = _CJK_UNITS[char]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
            else:
                section += (number or 1) * unit
            number = 0
        else:
            return None
    return total + section + number


def _number_of(text: str) -> Decimal | None:
    """The number a title states, or None when it states none or several without a marker."""
    if not text:
        return None
    match = _CHAPTER_RE.search(text)
    if match:
        raw = match.group("num")
        if any(char.isdigit() for char in raw):
            return _decimal(raw)
        value = _roman(raw)
        return Decimal(value) if value else None
    match = _CJK_RE.search(text) or _KOREAN_RE.search(text)
    if match:
        raw = match.group("num")
        cjk_value: Decimal | int | None = (
            _decimal(raw) if raw.isdigit() else _cjk_number(raw)
        )
        return Decimal(cjk_value) if cjk_value else None
    match = _LEADING_RE.match(text)
    if match:
        return _decimal(match.group("num"))
    return None


def _matches(title: str, marker: str) -> bool:
    """Whether ``title`` starts with ``marker`` as a word (``extra`` matches ``Extra 5``)."""
    if not title.startswith(marker):
        return False
    rest = title[len(marker) :]
    return not rest or not rest[0].isalpha()


# "Chapter 12½" means 12.5; NFKC would turn the fraction into "1⁄2" and read 121.
_FRACTIONS = {
    "½": ".5",
    "⅓": ".33",
    "⅔": ".67",
    "¼": ".25",
    "¾": ".75",
    "⅕": ".2",
    "⅖": ".4",
    "⅗": ".6",
    "⅘": ".8",
    "⅙": ".17",
    "⅚": ".83",
    "⅐": ".14",
    "⅛": ".125",
    "⅜": ".375",
    "⅝": ".625",
    "⅞": ".875",
}
_FRACTION_RE = re.compile(r"(?<=\d)\s*([" + "".join(_FRACTIONS) + "])")


def parse_title(title: str | None) -> ParsedTitle:
    """The ``ParsedTitle`` of a chapter title: its kind, then its number from what is left."""
    title = _FRACTION_RE.sub(lambda match: _FRACTIONS[match.group(1)], title or "")
    text = unicodedata.normalize("NFKC", title).strip()
    kind = KIND_MAIN
    rest = text
    # The longest marker first, so "side story" wins over "extra".
    for marker, marker_kind in _MARKER_INDEX.get(text[:1].lower(), ()):
        if _matches(text.lower(), marker):
            kind = marker_kind
            rest = text[len(marker) :]
            break
    number = _number_of(rest)
    if number is None and kind != KIND_MAIN:
        number = _number_of(text)
    return ParsedTitle(
        number=number,
        number_source=NUMBER_SOURCE_PARSED
        if number is not None
        else NUMBER_SOURCE_NONE,
        kind=kind,
    )
