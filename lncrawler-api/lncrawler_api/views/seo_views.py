"""Server-rendered pages for crawlers and social scrapers.

The public site is a client-side SPA, so non-JS clients (AI crawlers, search
bots, link-preview fetchers) only ever saw an empty shell. nginx rewrites those
User-Agents from the public content URLs to these views internally, so the URL
seen by the client is unchanged and canonical links stay consistent.

These pages are read-only: they never increment view counters and never expose
adult/R18 novels (matching the sitemap filters).
"""

import json
import os
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from django.conf import settings
from django.db.models import Q, QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render

from lncrawler_api.models import Novel, NovelFromSource
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.source_helpers import resolve_output_path
from lncrawler_api.utils import build_media_url, resolve_novel_slug
from lncrawler_api.utils.chapter_access import body_path, display_number
from lncrawler_api.utils.chapter_label import get_labeler
from lncrawler_api.utils.chapter_utils import get_chapter
from lncrawler_api.utils.query_helpers import public_novels, rank_sources
from lncrawler_api.utils.seo import _clean_text, _sanitize_body

SITE_URL = settings.SITE_URL.rstrip("/")
SITE_NAME = "LNCrawler"
DEFAULT_OG_IMAGE = f"{SITE_URL}/og-image.webp"

# Sitewide Organization entity, emitted on every page so answer engines resolve
# "LNCrawler" as a single entity. sameAs lists the only canonical external
# profile we have.
ORG = {
    "@context": "https://schema.org",
    "@type": "Organization",
    "@id": f"{SITE_URL}/#organization",
    "name": SITE_NAME,
    "url": f"{SITE_URL}/",
    "sameAs": ["https://github.com/jere344/LNCrawler"],
}

# Source/chapter pages can materialise a whole archive on first reader access,
# so let edges and crawlers reuse them for a while.
PAGE_CACHE_SECONDS = 3600


def _pick_default_source(
    novel: Novel, sources: list[NovelFromSource]
) -> NovelFromSource:
    """The novel's canonical source among ``sources`` (see services/novel_naming.py), else the best ranked in NAMING_LANGUAGE."""
    canonical = next((s for s in sources if s.pk == novel.canonical_source_id), None)
    picked = canonical or rank_sources(sources, [settings.NAMING_LANGUAGE])
    assert picked is not None  # callers pass a non-empty source list  # noqa: S101 -- invariant established by the caller/loader above
    return picked


def _source_image(source: NovelFromSource) -> str:
    for path in (source.overview_picture_path, source.cover_path):
        if path and os.path.exists(resolve_output_path(path) or ""):
            url = build_media_url(path)
            if url:
                return url
    if source.cover_url:
        return source.cover_url
    return DEFAULT_OG_IMAGE


def _novel_image(sources: Iterable[NovelFromSource]) -> str:
    for source in sources:
        image = _source_image(source)
        if image != DEFAULT_OG_IMAGE:
            return image
    return DEFAULT_OG_IMAGE


def _chapter_label(chapter: Chapter, source: NovelFromSource) -> str:
    return get_labeler(source.language).label(chapter.title, display_number(chapter))


def _book_genres(
    source: NovelFromSource, tag_names: list[str], limit: int = 15
) -> list[str]:
    """The JSON-LD ``genre`` list of a source: its tags the vote flagged ``is_genre``, else its tags.

    ``tag_names`` is the caller's already-built tag-name list: the JSON-LD ``genre`` and the
    page's ``keywords`` read the same tags, so the fallback never rebuilds it. The flagged
    names are sorted, as the old ``Genre`` list was ordered by name.
    """
    names = sorted(tag.name for tag in source.tags.all() if tag.is_genre)[:limit]
    return names or tag_names[:limit]


def _jsonld(*objects: Any) -> str:
    payload = json.dumps((ORG, *objects), ensure_ascii=False)
    # Never let crawled text close the script tag.
    return payload.replace("<", "\\u003c")


def _render(
    request: HttpRequest,
    template: str,
    context: dict[str, Any],
    lastmod: datetime | None = None,
    status: int = 200,
) -> HttpResponse:
    response = render(request, template, context)
    response.status_code = status
    response["Content-Type"] = "text/html; charset=utf-8"
    response["Cache-Control"] = f"public, max-age={PAGE_CACHE_SECONDS}"
    # Same URL serves SEO HTML or the SPA shell depending on User-Agent, so any
    # shared cache must key on it.
    response["Vary"] = "User-Agent"
    if lastmod is not None:
        response["Last-Modified"] = lastmod.strftime("%a, %d %b %Y %H:%M:%S GMT")
    return response


def _gone(request: HttpRequest, status: int, message: str) -> HttpResponse:
    body = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='robots' content='noindex'></head><body>"
        f"<h1>{status}</h1><p>{message}</p></body></html>"
    )
    return HttpResponse(body, status=status, content_type="text/html; charset=utf-8")


def _load_page(
    request: HttpRequest,
    novel_slug: str,
    source_slug: str | None = None,
    source_queryset: QuerySet[NovelFromSource] | None = None,
) -> tuple[Novel, NovelFromSource | None] | HttpResponse:
    """The novel behind a page, and its source when source_slug is given.

    Returns (novel, source), with source None for novel pages, or an error
    response: 451 for a DMCA work, 404 for a missing or adult source.
    """
    # The canonical source names the novel in every page (str(novel)): loaded with it, not per query.
    novel = resolve_novel_slug(novel_slug, related=("canonical_source",))
    if novel.is_dmca:
        return _gone(request, 451, "This work is unavailable due to a DMCA request.")
    if source_slug is None:
        return novel, None
    if source_queryset is None:
        source_queryset = NovelFromSource.objects.select_related(
            "novel", "external_source"
        )
    source = get_object_or_404(
        source_queryset.filter(novel=novel), source_slug=source_slug
    )
    if novel.is_adult:
        raise Http404("Source not available")
    return novel, source


def seo_home(request: HttpRequest) -> HttpResponse:
    novels = (
        public_novels(Novel.objects.all())
        .order_by("-created_at")
        .select_related("canonical_source")
        .only("slug", "updated_at", "canonical_source__title")[:100]
    )
    description = (
        "Read thousands of Asian light novels online for free. Browse by "
        "popularity, rating or latest updates on LNCrawler."
    )
    website = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": SITE_NAME,
        "url": f"{SITE_URL}/",
        "potentialAction": {
            "@type": "SearchAction",
            "target": {
                "@type": "EntryPoint",
                "urlTemplate": f"{SITE_URL}/novels/search?query={{search_term_string}}",
            },
            "query-input": "required name=search_term_string",
        },
    }
    return _render(
        request,
        "seo/home.html",
        {
            "title": f"{SITE_NAME} - Read Light Novels Online",
            "description": description,
            "keywords": "light novels, web novels, read online",
            "canonical": f"{SITE_URL}/",
            "og_image": DEFAULT_OG_IMAGE,
            "og_type": "website",
            "jsonld": _jsonld(website),
            "novels": novels,
            "lang": "en",
            "site_url": SITE_URL,
        },
    )


def seo_novel(request: HttpRequest, novel_slug: str) -> HttpResponse:
    loaded = _load_page(request, novel_slug)
    if isinstance(loaded, HttpResponse):
        return loaded
    novel, _ = loaded

    sources = list(
        novel.sources.select_related("external_source")  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        .prefetch_related("authors", "tags", "alternative_titles")
        .exclude(Q(source_slug__isnull=True) | Q(source_slug=""))
    )
    if not sources or novel.is_adult:
        raise Http404("Novel not available")

    primary = _pick_default_source(novel, sources)
    synopsis = _clean_text(primary.synopsis, 320)
    author_names = [a.name for a in primary.authors.all()]
    description = (
        f"Read {novel} online. {synopsis}"
        if synopsis
        else f"Read {novel} online for free on {SITE_NAME}. "
        f"Available in {len(sources)} source(s)."
    )

    book: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Book",
        "name": str(novel),
        "url": f"{SITE_URL}/novels/{novel.slug}/",
        "inLanguage": sorted({s.language for s in sources if s.language})
        or primary.language
        or "en",
    }
    if author_names:
        book["author"] = [{"@type": "Person", "name": n} for n in author_names]
    if synopsis:
        book["description"] = synopsis
    if novel.updated_at:
        book["dateModified"] = novel.updated_at.isoformat()
    image = _novel_image(sources)
    if image:
        book["image"] = image
    ratings = list(novel.ratings.values_list("rating", flat=True))  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    if ratings:
        book["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": round(sum(ratings) / len(ratings), 1),
            "ratingCount": len(ratings),
            "bestRating": 5,
            "worstRating": 1,
        }
    tags = [t.name for t in primary.tags.all()][:15]
    genre_names = _book_genres(primary, tags)
    if genre_names:
        book["genre"] = genre_names
    if primary.novelupdates_url:
        book["sameAs"] = primary.novelupdates_url
    alt_titles = [t.name for t in primary.alternative_titles.all()][:5]
    if alt_titles:
        book["alternateName"] = alt_titles
    publisher = primary.original_publisher or primary.english_publisher
    if publisher:
        book["publisher"] = {"@type": "Organization", "name": publisher}

    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Home",
                "item": f"{SITE_URL}/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": str(novel),
                "item": f"{SITE_URL}/novels/{novel.slug}/",
            },
        ],
    }

    return _render(
        request,
        "seo/novel.html",
        {
            "title": f"{novel} - Read Light Novel Online | {SITE_NAME}",
            "description": description,
            "keywords": ", ".join([str(novel), *author_names, *tags][:15]),
            "canonical": f"{SITE_URL}/novels/{novel.slug}/",
            "og_image": image,
            "og_type": "book",
            "jsonld": _jsonld(book, crumbs),
            "novel": novel,
            "primary": primary,
            "sources": sources,
            "synopsis": synopsis,
            "languages": sorted({s.language for s in sources if s.language}),
            "chapter_total": sum(s.chapters_count for s in sources),
            "tags": tags,
            "lang": primary.language or "en",
            "site_url": SITE_URL,
        },
        lastmod=novel.updated_at,
    )


def seo_source(request: HttpRequest, novel_slug: str, source_slug: str) -> HttpResponse:
    loaded = _load_page(
        request,
        novel_slug,
        source_slug,
        source_queryset=NovelFromSource.objects.select_related(
            "novel", "external_source"
        ).prefetch_related("authors", "tags", "alternative_titles"),
    )
    if isinstance(loaded, HttpResponse):
        return loaded
    novel, source = loaded
    assert source is not None  # _load_page returns a source when source_slug is given  # noqa: S101 -- invariant established by the caller/loader above

    synopsis = _clean_text(source.synopsis, 320)
    source_name = source.external_source.source_name
    author_names = [a.name for a in source.authors.all()]
    description = (
        f"Read {source.title} from {source_name}. {synopsis}"
        if synopsis
        else f"Read {source.title} from {source_name} on {SITE_NAME}."
    )
    image = _source_image(source)
    chapterlist_url = (
        f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/chapterlist/"
    )

    book: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Book",
        "name": source.title,
        "url": f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/",
        "inLanguage": source.language,
        "bookFormat": "https://schema.org/EBook",
    }
    if author_names:
        book["author"] = [{"@type": "Person", "name": n} for n in author_names]
    if synopsis:
        book["description"] = synopsis
    if image:
        book["image"] = image
    tags = [t.name for t in source.tags.all()][:15]
    genre_names = _book_genres(source, tags)
    if genre_names:
        book["genre"] = genre_names
    if source.novelupdates_url:
        book["sameAs"] = source.novelupdates_url
    alt_titles = [t.name for t in source.alternative_titles.all()][:5]
    if alt_titles:
        book["alternateName"] = alt_titles
    publisher = source.original_publisher or source.english_publisher
    if publisher:
        book["publisher"] = {"@type": "Organization", "name": publisher}
    if source.last_chapter_update:
        book["dateModified"] = source.last_chapter_update.isoformat()

    # Aggregate ratings live on the novel, not the source.
    ratings = list(novel.ratings.values_list("rating", flat=True))  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    if ratings:
        book["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": round(sum(ratings) / len(ratings), 1),
            "ratingCount": len(ratings),
            "bestRating": 5,
            "worstRating": 1,
        }

    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Home",
                "item": f"{SITE_URL}/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": str(novel),
                "item": f"{SITE_URL}/novels/{novel.slug}/",
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": source_name,
                "item": f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/",
            },
        ],
    }

    return _render(
        request,
        "seo/source.html",
        {
            "title": f"{source.title} ({source_name}) - Read on {SITE_NAME}",
            "description": description,
            "keywords": ", ".join(
                [source.title, source_name, *author_names, *tags][:15]
            ),
            "canonical": f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/",
            "og_image": image,
            "og_type": "book",
            "jsonld": _jsonld(book, crumbs),
            "novel": novel,
            "source": source,
            "source_name": source_name,
            "synopsis": synopsis,
            "chapterlist_url": chapterlist_url,
            "lang": source.language or "en",
            "site_url": SITE_URL,
        },
        lastmod=source.last_chapter_update or source.updated_at,
    )


def seo_chapterlist(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> HttpResponse:
    loaded = _load_page(request, novel_slug, source_slug)
    if isinstance(loaded, HttpResponse):
        return loaded
    novel, source = loaded
    assert source is not None  # _load_page returns a source when source_slug is given  # noqa: S101 -- invariant established by the caller/loader above

    labeler = get_labeler(source.language)
    chapters = [
        {
            "chapter_id": chapter.chapter_id,
            "has_content": chapter.has_content,
            "display_title": labeler.label(chapter.title, display_number(chapter)),
        }
        # Chapter rows (not a values_list) so the label shows the number readers see
        # ``only`` keeps the query to the four columns it needs.
        for chapter in source.chapters.order_by("chapter_id").only(  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            "chapter_id", "title", "has_content", "number"
        )
    ]
    count = source.chapters_count
    source_name = source.external_source.source_name
    image = _source_image(source)
    canonical = f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/chapterlist/"

    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Home",
                "item": f"{SITE_URL}/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": str(novel),
                "item": f"{SITE_URL}/novels/{novel.slug}/",
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": f"{source_name} chapters",
                "item": canonical,
            },
        ],
    }

    return _render(
        request,
        "seo/chapterlist.html",
        {
            "title": f"Chapter List - {source.title} ({source_name}) | {SITE_NAME}",
            "description": (
                f"Browse all {count} chapters for {source.title} from source "
                f"{source_name} on {SITE_NAME}. Read light novels online with a "
                f"clean reading experience."
            ),
            "keywords": f"{source.title}, {source_name}, chapter list, read light novel",
            "canonical": canonical,
            "og_image": image,
            "og_type": "website",
            "jsonld": _jsonld(crumbs),
            "novel": novel,
            "source": source,
            "source_name": source_name,
            "chapters": chapters,
            "count": count,
            "lang": source.language or "en",
            "site_url": SITE_URL,
        },
        lastmod=source.last_chapter_update or source.updated_at,
    )


def seo_chapter(
    request: HttpRequest, novel_slug: str, source_slug: str, chapter_number: int
) -> HttpResponse:
    loaded = _load_page(request, novel_slug, source_slug)
    if isinstance(loaded, HttpResponse):
        return loaded
    novel, source = loaded
    assert source is not None  # _load_page returns a source when source_slug is given  # noqa: S101 -- invariant established by the caller/loader above
    chapter = get_object_or_404(source.chapters, chapter_id=chapter_number)  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    if not chapter.has_content:
        raise Http404("Chapter content not available")

    absolute_path = source.absolute_source_path
    parsed = (
        get_chapter(absolute_path, body_path=body_path(chapter))
        if absolute_path
        else None
    ) or {}
    body = parsed.get("body") or ""
    if not body:
        raise Http404("Chapter content not available")

    images_path = (
        build_media_url(f"{source.source_path}/images") if chapter.images else None
    )
    body = _sanitize_body(body, images_path)

    label = _chapter_label(chapter, source)
    source_name = source.external_source.source_name
    description = f"Read {label} of the light novel {source.title}. " + _clean_text(
        body, 150
    )
    image = _source_image(source)
    canonical = (
        f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/"
        f"chapter/{chapter.chapter_id}/"
    )

    article: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Chapter",
        "name": label,
        "headline": f"{label} - {source.title}",
        "url": canonical,
        "inLanguage": source.language,
        "isPartOf": {
            "@type": "Book",
            "name": source.title,
            "url": f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/",
        },
        "publisher": {"@id": f"{SITE_URL}/#organization"},
    }
    if image:
        article["image"] = image

    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Home",
                "item": f"{SITE_URL}/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": source.title,
                "item": f"{SITE_URL}/novels/{novel.slug}/{source.source_slug}/",
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": label,
                "item": canonical,
            },
        ],
    }

    return _render(
        request,
        "seo/chapter.html",
        {
            "title": f"Read {label} - {source.title} | {SITE_NAME}",
            "description": description,
            "keywords": f"{source.title}, {source_name}, {label}, read light novel",
            "canonical": canonical,
            "og_image": image,
            "og_type": "article",
            "jsonld": _jsonld(article, crumbs),
            "novel": novel,
            "source": source,
            "source_name": source_name,
            "chapter": chapter,
            "label": label,
            "body": body,
            "lang": source.language or "en",
            "site_url": SITE_URL,
        },
        lastmod=source.last_chapter_update or source.updated_at,
    )
