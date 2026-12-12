# Adding a source — fast path

Goal: one pass per source, no re-discovery. §6b is the quality-control pass for new and existing sources. §7 is for the coordinator; agents can skip it.

## 0. Decide first

- **No MTL** (machine-translated, Vietnamese "convert"/"cv", AI/LLM-polished, "edited MTL", AI draft then human-edited). MTL is a property of the **site** — or, on a mixed site, of the novel's own label — never of a single chapter: a site that machine-translates its catalog is an MTL site, while a few MTL chapters in an otherwise clean novel do not make it one, and those novels are kept (the deletion rule is §8 of `docs/crawler-v3.md`, from the repo root). Disable it with a `sources/disabled.yaml` row (see the recipe below): `reason = "mtl"`, `disable_reason = "Machine-translated (MTL) content — extremely low quality, intentionally excluded"` — a row reads no novel, so it sets no per-novel value (no `has_mtl`, no `is_adult`). Tells: "MTL"/"convert"/"AI translated" in footer or synopsis, no translator credits, every chapter bulk-imported. Mixed catalog with a per-novel MTL flag → implement, filter MTL novels out of search/browse, set `has_mtl = True` on that novel (readnovel_eu, royalroad): the v3 adapter maps it to `translation_type = "mtl"` in the record (`lncrawl/legacy_v2/adapter.py`, `_translation_type`), and a §3 disclosure in the synopsis maps the same way. A disclosure inside a chapter body is only a flag in `verify`'s scorecard, never a verdict.
- **Mirror aggregator** (catalog copied from other sites: per-novel `domain`/`source` field, identical text): if the mirrored hosts exist in `sources/` → a `disabled.yaml` row with `reason = "mirror"` and the text "mirror of X (already covered by x.py)". No such field: look for the mirrored site's markers in chapter bodies (footer, "© X", heading artifacts). LLM-rewritten synopses alone ≠ MTL.
- **Paywall, judged per novel**: the site is live when at least 3 novels, or at least 20% of the catalog, have 80% or more of their chapters free. Locked chapters (VIP, coins, membership, password, free preview window) are always skipped and their count logged; a mostly-locked novel stays listed. A `disabled.yaml` row (`reason = "paywall"`, locked share in `disable_reason`) only when the free content is negligible. Missing chapters are not locked chapters. Chapters hosted off-site (Patreon, Google Docs, another domain) are not read; say so generically in the docstring.
- **Live but unworkable** (hard bot wall, paywall, encryption) → a `disabled.yaml` row; `disable_reason` says what blocks it and how it was tested (curl_cffi / browser).
- **Disabling a site is a `disabled.yaml` row, not a stub file** — write no `.py` for it. The row recipe (three fields that carry the decision; the file's header states the format):

  ```yaml
  - domain: "example.org"            # normalized host of the first base_url (its identity)
    hosts: ["www-alias.example"]     # the other hosts it answered to ([] if none)
    reason: "blocked"                # mtl / paywall / dead / blocked / not_novel / mirror / other
    disable_reason: "Cloudflare challenge also in a real browser; no public API"
    date: "2026-12-11"               # REQUIRED for a newly disabled site (YYYY-MM-DD)
    tested: "curl_cffi scraper + real browser, home and one chapter"   # REQUIRED too
  ```

  `reason` is the machine-readable bucket (the values of `DISABLE_KINDS` in `lncrawl/core/crawler.py`; `tests/test_source_disable_kind.py` refuses a row without a valid one) and `disable_reason` the prose that names the evidence. For an MTL site the bucket is `reason = "mtl"` — a YAML row has no crawler, so it sets no `disable_kind` attribute; that attribute survives only on a source disabled in code (today just `multi/wtrlab.py`). Values must be double-quoted strings, `null`, or (for `hosts`) a flow list — the loader rejects a bare value, so a trailing `# comment` on the value line is an error, not a comment. `date`/`tested` are enforced by that same test for any row beyond the 254 migrated ones it allowlists, not by the loader. `domain` must already be normalized (`normalize_source_name` of the host: lowercase, no `www.` — a hyphen becomes a space, as in `keys.lock`) and must not be a host any crawler serves: the registry lint fails on the collision. When the site had a crawler file, delete it and move its `keys.lock` line to that file's tombstone section (D-24). An enabled source sets no `disable_kind`.
- **Dead / parked / spam / not a novel site** → no file, one report line `domain | none | skipped | reason`.
- **Too small**: fewer than 5 novels on the site itself (count the site's own novel list, not NovelUpdates/NovelFinder "series", which include dropped or off-site works; dropped novels, one-shots and short works with real story text count; a lone teaser of a dropped work does not) → no file, `skipped | too small (N novels)`.
- **Manga / manhwa / comics** (image chapters) → no file, `skipped | manga`. Mixed site: implement the novels only and drop comic entries from search/browse.
- **No hardcoded catalogs**: never list novels, novel pages, slugs, titles, statuses or per-novel regexes in the source (`novel_labels = {...}`, `_NOVELS = [...]`, `_PAGES`, `"Isekai Kansha"` prefixes). A novel newly posted on the site must work with no edit. Discover novels from the site: Blogger label list or pages feed, WordPress categories (WP.com: `public-api.wordpress.com/rest/v1.1/sites/<host>/categories`), an index/menu page, the site API. Opaque label codes take their title from the novel's index page or the post-title prefix ("<Title> - Chapter N"), and the raw code only as a last resort. Site-level constants that list no novel are fine (an index URL, a regex of non-novel words like `announcement|raw|illustration`). No dynamic route at all → a `disabled.yaml` row saying so.
- Prefer original / raw / human-translated content. Don't commit; don't touch unrelated files.

## 1. Environment and layout

- A venv with the deps is given in your brief; run `python -I` with `sys.path` set to `lncrawler-crawler/`. (Creating one: `pip install curl_cffi==0.16.3 beautifulsoup4==4.15.0 lxml==6.1.3 lxml_html_clean==0.4.5 requests==2.34.2 tenacity==9.1.4 python-slugify==9.1.2 pillow==12.3.0 text-unidecode==1.3 pydantic==2.14.4 xxhash==4.1.0` — the last two build and validate the v3 record.)
- Path: `sources/<lang>/<first-letter>/<stem>.py`. Digit-leading names live flat (`zh/23qb.py`); some langs are flat (check `ls sources/<lang>`); Japanese → `ja/`. Stem must be importable: `-`/`.` → `_` (`berrys_cafe.py`). Create the letter folder if missing.
- `base_url` must be a literal str or list of literals (AST-indexed), or built from string constants written in the same file (`_BASE = "https://site/"` then `base_url = [_BASE]`). Include aliases/redirect hosts. A source the static scan cannot read is unreachable through the lazy lookup: `prepare_crawler(<novel url>)` raises `No crawler available for host` even though the file loads in a full walk.
- **A source's identity is its `key`** (`lncrawl/core/keys.py`), derived on the base class from the host of the first `base_url`; do not write it. Changing that host is a *new* identity, which `sources/keys.lock` (checked by `tests/test_source_keys.py`) refuses: when the site moves, keep the old identity by writing `key = "<old host, normalized>"` in the class body, never by editing `keys.lock`. A subclass on another domain gets its own key; a `key` written on a parent class is not inherited.
- A chapter's identity is `chapter_key(url)` (§2.3), also derived: the URL path plus its sorted query, without the domain or tracking parameters. Override `def chapter_key(self, url)` only when the site exposes a chapter id.
- **You never write `meta.json` or chapter files.** A source fills the `Crawler` attributes (`novel_title`, `chapters`, …); the downloader writes the bodies to `json/<sha1(key)[:16]>.json` and the legacy_v2 adapter builds the typed v3 `Record` (`lncrawl/core/record.py`, `record_version = 3`) that `save_metadata` writes as `meta.json` — the only writer. The record names each body in `body_file`; the importer copies it to the DB's `body_ref`. Set neither by hand.
- Before writing, `grep -rn "<domain>" sources/` (the host may hide under another name, and `sources/disabled.yaml` rows count too); improve the existing file instead of adding one — the loader keeps the last class per host, and a disabled row for the host must go before a crawler serves it.

## 2. Triage (before any code)

`getent hosts site` first: failure or `::1`/`127.0.0.1`/`0.0.0.0` = dead. Then probe **through the crawler's scraper** — it already impersonates Chrome (curl_cffi), so plain-curl 403s are often false bot walls (Royal Road, mvlempyr, uukanshu pass this way):

```python
import sys; sys.path.insert(0, "<lncrawler-crawler dir>")
from lncrawl.core.crawler import Crawler
class P(Crawler):
    base_url = "https://site/"
    def read_novel_info(self): ...
    def download_chapter_body(self, c): ...
p = P(); p.initialize()   # __init__ doesn't call initialize(); needed in every smoke test
r = p.scraper.get("https://site/", timeout=20)   # raw: get_response() raises on 4xx and hides the body
print(r.status_code, r.text[:300])
```

Check page text and final URL, not just status: shutdown banners, for-sale and spam pages return 200.

| Signal (via scraper) | Action |
| --- | --- |
| `__NEXT_DATA__` / `_next/data`, `/api/`, `wp-json`, RSS, Blogger feeds, MediaWiki API | use the JSON, don't scrape HTML |
| Madara / NovelFull / MangaStream / NovelMTL look | `python -I tools/match_template.py <home> <novel> <chapter>`; `use <Template>` → subclass it. "partial match" is often a false positive (one selector hit). A template source is still a small `.py` subclass in `sources/` — there are no config-only sources yet (spec §6.2/4.3 is not implemented), so custom code is for whatever no template matches, not a shortcut around trying one |
| Static HTML | `Crawler` + bs4 |
| 403 / "Just a moment" / turnstile / Anubis | check in a real browser (built-in pane). Data via XHR → call that API (often unwalled). Still stuck → a `disabled.yaml` row, `reason = "blocked"`, "also blocked in a real browser". Never solve interactive challenges |
| Login / coins / VIP for bodies; free preview window (first N chapters only: tadu, faloo, 17k) | a `disabled.yaml` row, `reason = "paywall"` — partial novels are worse than none |
| Body encrypted, signed API + protobuf (neopage), chapter URL built by obfuscated per-page JS (8book), font glyph remapping (kawebook), server-side truncation (bilinovel "內容加載失敗") | a `disabled.yaml` row, don't keep probing |
| Custom captcha form (e.g. `vb_challenge`), not Turnstile/Anubis | a `disabled.yaml` row, "custom captcha gate"; never solve |
| Click-through interstitial before the site (wuxia.blog) | a `disabled.yaml` row if the gate is a JS button with no plain-GET target; otherwise follow the link |
| JS "Redirecting..." page posting to a third-party router or parking host (boxnovel) | parked → no file, one report line |
| Host resolves but connections time out | dead unless another route answers |
| Local TLS failure (curl error 60, CA gap) | probe with `p.scraper.get(url, verify=False)`; the shipped file keeps default TLS |
| Page-embedded API token that returns 401 without it | don't reuse it in the source; if that is the only way in, a `disabled.yaml` row saying so in `disable_reason` |
| Free preview then paywall (lorenovels, ~ch. 65) | binary-search the chapter number, one body request per probe, to find the boundary; a `disabled.yaml` row, `reason = "paywall"` |

Routes that kept paying off:
- WordPress REST: categories = novels, posts = chapters. The API can live on another domain (mvlempyr → chap.heliosarchive.online): check the front-end JS.
- Blogger: `/feeds/posts/default/-/<label>?alt=json`; if feeds are disabled, HTML label pages `/search/label/<x>` (xbookcn).
- Novel page shows ~30 chapters / "load more": the full list is an `/ajax/...` endpoint named in inline JS (`grep -oE '[A-Za-z]+Url\s*=\s*"[^"]+"'`; NovelPing `/ajax/chapter-archive?novelId=`).
- Next.js/RSC chapter lists behind `onClick`: grep JS chunks for fetch URLs. POST-only API (405 on GET): field names are in the JS bundle.
- Always count chapters from the list/API, not the novel page.

## 3. Known traps

- Search param / listing URL from specs are often wrong (`tukhoa` → `search`; `/top/` → `/topfull/allvisit/N.html`). Site search may post to a third-party host or Google CSE → no usable search (§4b).
- Covers: `data-src` / `data-original` / `_src` before `src`; `self.image_url(img)` handles these.
- Scope chapter-list selectors to the main container (sidebars reuse them). Chapter bodies may sit between nav markers (piaotia: `div.toplink`…`div.bottomlink`). API `link` may point to an announcement page.
- `absolute_url()` drops a trailing `/`; re-add before `urljoin` with relative pager links (kanunu8).
- Pagination: `?page=N`, `/trang-N/`, `page~N`; endpoints that repeat the last page → stop when a page adds no new URLs.
- GBK/Big5: `encoding="gbk"` on `get_soup`; GBK forms: `post_soup(url, data="k=" + quote(q.encode("gbk")), headers={"Content-Type": "application/x-www-form-urlencoded"})`. DEDE/jieqi search allows ~1 query/60 s, else a "信息提示" page → return `[]`, no retry loop. curl error 16 on HTTP/2 → `http_version='v1'`.
- `get_json` sites often need `Referer` / `Origin` / `X-Requested-With`.

## 4. Metadata checklist

Novel: `novel_title`, `novel_author` (join multiple), `novel_cover` (absolute, not a placeholder), `novel_synopsis` (no site boilerplate), `alternative_titles`, `self.genres` / `self.tags` kept separate when the site distinguishes them (the adapter preserves the split; otherwise everything in `novel_tags` lands as tags), `self.status = NovelStatus.ongoing|completed|hiatus|unknown` (`from lncrawl.models import NovelStatus`; not on the base class, read via getattr — parse it, don't hard-code; the adapter maps `Hiatus` → `On Hiatus` and a source's single status goes to the record's `translation_status`, `original_status` stays empty), `language` (the language of the text you extract — `en` for a site that serves English translations, not the work's original language; the text direction comes from it, so don't set `is_rtl`, which nothing in the record reads. The record's `original_language` exists (§2.1) but a v2-interface source has no knob for it today — the adapter leaves it empty), `has_mtl` (when the site labels that novel machine-translated → `translation_type = "mtl"` in the record), `is_adult` / `login_required` when true, translators via `self.translators`. Volumes: every `chapter.volume` exists, no empty volumes; single-chapter story = one Volume + one Chapter at `novel_url`.

Volume covers: when the site shows one image per volume, set `Volume(id=..., title=..., cover_url=...)` (absolute URL, from a page or API response `read_novel_info` already fetches; `self.image_url(img)` for HTML). The downloader inserts it right after the title of the volume's first chapter, on novels with at least two volumes. Leave it out when the site has none: never reuse `novel_cover` or a placeholder, and no extra request per volume unless the volume has its own page already being fetched. EPUB templates: `self.book_cover_url(book)`.

Chapters: ids sequential from 1 in reading order (reverse newest-first lists); dedupe URLs; skip VIP/locked (lock icon or a class like 17k `span.ellipsis.vip`) and log the count — or raise `LockedChapter` from `download_chapter_body`, which records the chapter as `locked` with no body. The chapter `number` is not yours to set: the shared parser (`lncrawl/core/numbering.py`) derives it from the title (`number_source = parsed`, or `none` when ambiguous), and `kind` defaults to `main` — set `kind="side"|"prologue"|"epilogue"|"illustration"|"notice"` on the `Chapter` only when the site itself marks the chapter that way. Body: no ads, scripts, nav, watermarks (Royal Road hides anti-piracy lines with classes from a `<style>` block).

Version: bump `version` (class attribute, default 1, so `version = 2`, then 3, ...) only when a fix changes the chapter bodies already downloaded, e.g. truncated text or ads left in the body. Use it sparingly: the next update of every novel on the source refetches all its chapters, which is slow and hits the site hard. Metadata is refreshed on every update, and new chapters and changed chapter URLs are picked up without a bump, so don't bump for fixes to novel metadata, titles, volumes, the table of contents, search or browse. Leave it out of new sources.

Make the bump non-breaking when the stored bodies can be fixed without the site (§6c): then nothing is refetched.

Listings:
- `search_novel(query)` → `SearchResult(title, url, info, cover)` as the site's search returns them, without filtering on query terms (alternative titles would be lost; multi-source ranking sorts them). At most `MAX_RESULTS_PER_SOURCE` (50, `lncrawl/core/search.py`) are kept, so fetch only the first page(s). Status/chapters/latest in `info`. `cover` comes only from what the search response already contains (`self.image_url(img)` for HTML, `self.absolute_url(...)` for JSON), never an extra request per result; omit it rather than returning a site placeholder. No search at all → `[]` + docstring.
- `browse_novels(offset, limit)` → popular/ranking; returns ≤ `limit`; fetch only the pages needed. Genre listings have no hook: iterate them inside `browse_novels` (naver_novel).

## 4b. Politeness (don't get flagged on first indexing)

Harvest walks `browse_novels` on every new source and many jobs hit one host; a ban loses the source for every user.

- `self.init_executor(ratelimit=1)` in `initialize()` for any sizeable site (wraps every HTTP call). 429 + `Retry-After` is already handled; never retry-loop on 403/challenge — fail fast.
- Every loop has a page cap and stops when a page adds nothing new. Prefer max `per_page`.
- **No usable site search but an enumerable catalog** → `lncrawl/core/catalog_cache.py` `cached_catalog(key, builder, ttl=timedelta(days=7), build=...)` (example: `sources/en/m/mvlempyr.py`):
  - Shared on disk (`LNCRAWL_CACHE_DIR`), one build at a time (flock).
  - **Only `warm_catalog(self) -> int` builds** (`build=True`); the `warm_catalogs` scheduler task calls it every 12 h. `search_novel`/`browse_novels` read only and raise `LNException` at once if the catalog is missing — multi-source search has a 40 s budget (`lncrawl/core/search.py`) and drops a raising source.
  - Builder: sequential, `time.sleep(random.uniform(1.0, 2.5))` between pages, raise on 403/challenge, raise if page 1 (or a genre's page 1) is empty or the total is implausibly small — never return a partial catalog. Store small JSON records (title, url, author, status).
- Live tests: a few pages only (monkeypatch the page cap); never build a full catalog during development.

## 5. Skeleton

```python
# -*- coding: utf-8 -*-
"""Site — what it hosts, language, route used (API/HTML), quirks."""
import logging
from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)


class XCrawler(Crawler):
    base_url = ["https://example.com/"]
    language = "xx"

    def initialize(self):
        self.init_executor(ratelimit=1)

    def search_novel(self, query): ...
    def browse_novels(self, offset=0, limit=50): ...
    def read_novel_info(self): ...
    def download_chapter_body(self, chapter) -> str: ...
```

A site that must not be crawled gets no class at all — one row in `sources/disabled.yaml` instead (§0's recipe: `domain`, `reason`, `disable_reason`, plus `date` and `tested` for a new disabling). The one exception still in code is a full implementation someone deliberately kept disabled (`multi/wtrlab.py`); never add a row for a host such a file serves.

Helpers: `get_soup(url, headers=, encoding=)`, `get_json`, `post_soup`, `absolute_url`, `resolve_bounded([(fn, *args), ...])` (ordered parallel fetches), `self.cleaner.extract_contents(tag)` (for an API HTML fragment use `self.make_soup(html).body`).

## 6. Verification

1. `ast.parse`; duplicate-host scan over `sources/**/*.py` **and** the hosts of `sources/disabled.yaml` (normalise `www.` and trailing `/`; a disabled host must not also be a crawler's — the registry lint enforces it).
2. Real class, **fresh instance per novel** (chapters accumulate otherwise), `initialize()` first: `search_novel`, `browse_novels(0, 20)` and `(20, 10)`, `read_novel_info` on a completed and an ongoing novel, `download_chapter_body` on first and last chapter (print counts + first 150 chars).
3. Report what was verified live vs only parsed, and attach the `verify --live` scorecard (§6b) — it is the review artifact, not a prose claim that it worked.

## 6b. Quality control: the `verify` scorecard

Run `verify` on every new source and when re-auditing existing ones (§6.3, item 1.8). One run, one scorecard, pass/fail per check — review means reading the scorecard, not a dump:

```bash
# live: fetch one novel of the source now (first/middle/last chapter, cover, search/browse)
docker compose exec api python manage.py verify <host-or-key> --live [--url NOVEL_URL] [--query TERM]
docker compose exec api python manage.py verify sources/<lang>/<x>/<stem>.py --live --url NOVEL_URL
# offline: a record already on disk (meta.json, its folder, or a source name in the library)
docker compose exec api python manage.py verify <source>
```

Every check is reported on every run — volumes, genres, groups, volume covers, site-given chapter numbers, search/browse (live only), number order and parse rate over `kind = main` chapters, numbering gaps per volume, duplicate bodies, a footer line shared by ≥80% of bodies, chapters under 50 words, language vs the declared one, the cover (live only), locked chapters carrying a body. An empty denominator is `n/a`, never a pass. Exit 0 = pass, 1 = a check failed, 2 = the run could not be made. The §8 MTL flags (`cjk_residue`, `llm_leftover`, `disclosure`) are reported as `info` and never fail a source — they are the evidence for the per-site MTL decision in §0.

The scorecard cannot judge meaning, so still open the novel page next to it and check what no threshold sees:

Metadata:
- **Cover**: the book's cover, not a site logo, "no image" picture, default avatar or 1×1 pixel. No cover beats a placeholder: return `None` when the site serves its default image (match its file name).
- **Title**: no site suffix ("– Read Online"), no status or chapter count.
- **Authors**: people only. Not a date, word/chapter count, status, translator, "Unknown"/"N/A", or the label itself ("Author:"). Several authors joined with `, `.
- **Tags/genres**: genres and tags only. Not the status, a date, counts, the author, the language, rating, "Novel"/"Web Novel" type labels, or the site's whole genre menu (same list on both novels = sidebar scraped).
- **Other fields shown on the page are extracted, each into its own attribute**: `status` (parsed, not hard-coded), `alternative_titles`, `novel_edition` (Web Novel / Light Novel / Raw / Official translation), `translators`, `editors`, `original_publisher`, `english_publisher`, `is_adult` for an R18 catalog. A value pasted into the synopsis or tags instead is a bug.
- **Synopsis**: the blurb only. No "Read more/Show less", labels and values of other fields (Author:, Genre:, Status:, Alternative names:), chapter links, site boilerplate shared by every novel, ratings, or the whole page text. Paragraph breaks kept. Empty is acceptable only when the site has none.

Chapter list:
- Count matches the site, ids 1..N in reading order (not newest first), no duplicate URLs, locked/VIP chapters skipped.
- **Titles**: the chapter's title only. No appended date, "x days ago", view/word count, "NEW"/"HOT"/lock badges, novel name prefix, or whitespace runs. Empty title → leave it empty (the record writes `#<id>`), don't invent one.
- **Volumes**, when the site groups chapters (headings, tabs, "Volume N" sections, separate volume pages):
  - extracted as `Volume`s, not flattened into one list; a flat list whose titles say "Vol. 3 Chapter 2" while the site has volume headings is a bug;
  - titles are the site's volume names, not "Volume 1" when the site has a real one, and without chapter counts or dates;
  - boundaries: the first and last chapter of each volume match the site, no chapter in two volumes, no empty volume, volumes in reading order;
  - covers: the volume's own image when the site shows one per volume; never the novel cover or a placeholder repeated on every volume (§4).

Chapter bodies (compare a few against the live page):
- Paragraphs are `<p>` blocks (or kept `<br>` breaks), not one merged wall of text, not one `<p>` per sentence fragment broken mid-line, no runs of empty `<p>`.
- None of: scripts, styles, iframes, forms, ad slots, share/vote buttons, nav ("Previous/Next chapter", "Table of contents", 上一章/下一章), comment sections, author-note widgets.
- **No watermarks**: "read at/on <site>", site name or URL lines, "find the original at", "if you are reading this on another site", 本章未完/请记住/最新章节, Patreon/Ko-fi/Discord begging blocks added by the aggregator (a translator's own short note at the end is content), anti-piracy lines hidden with CSS classes or `display:none` (Royal Road). Lines repeated across chapters of different novels are almost always a watermark.
- Text decodes cleanly (no mojibake, no `�`), no obfuscation substitutions (glyphs swapped for placeholders like `N` or private-use characters), images have absolute URLs, the chapter is complete (compare the last line with the site; "loading"/"continue reading" endings mean pagination or an AJAX part is missed).

Fix in the source file, rerun `verify`, and bump `version` only when the body fix changes chapters already downloaded (§4).

## 6c. Non-breaking versions (body migrations)

A bump refetches every stored chapter of the source. When the new body only drops or rewrites content that the stored body still contains, fix the stored chapters instead:

```python
from lncrawl.core import body_migrations

    version = 2
    body_migrations = {2: "_migrate_v2"}

    def _migrate_v2(self, body, chapter):
        return body_migrations.drop_matching(body, _WATERMARK_RE)
```

- On update, a chapter stored at version `v` goes through every step from `v + 1` to `version`. If each step has a method, the body is fixed on disk and not refetched. A version missing from `body_migrations` is breaking: its chapters are refetched. A method returns `None` to refetch one chapter (a marker it needs is missing).
- The method gets the body as the old `download_chapter_body` returned it (the downloader keeps the `<h1>` and volume cover aside, and drops a repeated title line afterwards) and the stored chapter dict. The cleaner has already stripped classes and most attributes: match text and tag names, never CSS classes. Helpers in `lncrawl/core/body_migrations.py`: `drop_matching`, `drop_blocks`, `sub_text`. Reuse the regexes the download path uses.
- **Non-breaking**: watermark or nav lines, begging blocks, site credits, stray characters, a leading title line, unwrapping a wrapper. **Breaking**: a new container or selector, missing or truncated text (pagination, second request), lost line breaks, removals that can only be found by class or hidden style, decoding fixes.
- Verify on live chapters: `python -I tools/check_migration.py <source.py> [--novel URL] [--chapters 6] [--old-ref HEAD]`. It downloads the same chapters with the old code (the source and core at `--old-ref`) and the current code, migrates the old body and compares. Every chapter must be `same` or `refetch`; "(old body already identical)" means the sample didn't hit the removed content, so try another `--seed` or novel.

## 7. Coordinator notes

- Triage agents give one line per candidate (engine, data route, blocked via scraper?, MTL?, catalog size, verdict); then one agent per accepted source probes and implements in one context.
- Give each agent the brief (venv, hosts list, scratch-file prefix, no-MTL and politeness rules) up front; mid-run policy changes cost a round trip each.
- End with one reviewer over the whole diff, then one fix pass.
- The 10k candidate list lives outside the repo (one domain per line, from the harvest candidate table or a prod export); per-site buckets from the one-off triage run were leads only, and `verify` is still what decides.
- Keep each Haiku agent under 100k tokens of context (above that it costs ~5×): at most 2–3 sources per QC or implementation agent, ~6 files per reviewer working from the diff only. A QC pass over 8 sources per agent ran at 200–350k.
