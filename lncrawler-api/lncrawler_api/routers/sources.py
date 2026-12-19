"""Sources and chapters (detail, chapter content, chapter list, gallery, vote).

Ported from DRF (``views/sources_views.py``, now deleted) so no part of the
resource is split across frameworks, EPUB download/prepare included. Operation
ids, tags, url names, descriptions,
response shapes and error bodies are pinned to the DRF originals; see
``api_project.ninja_api`` for the shared auth/error glue and
``lncrawler_api.pagination`` for the shared envelope. The vote transaction,
the lazy gallery list and the volume flag live in
``lncrawler_api.services.sources``; the source/chapter payloads still come
from the DRF serializers the novels, library, profile and reading-list
domains keep using, carried by the schemas in ``schemas.sources``.

Auth: every operation is optional-auth (DRF's ``AllowAny`` with the
requesting user read opportunistically for the viewer-aware fields --
reading position, bookmarks, ratings, the viewer's vote; a
present-but-invalid token still 401s, session writes still get the CSRF
check). Voting itself stays IP-keyed only, exactly as DRF had it.

``page``/``page_size``/``search``/``around``/``languages`` are declared for
the schema only (see ``paginate_items`` and the query serializers below):
Ninja must not validate them, or pydantic would rewrite the strict 400
texts the paginator and the old query serializers own.
"""

import os
from collections.abc import Mapping
from typing import Annotated, Any, cast

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, Sum
from django.http import FileResponse, HttpRequest, HttpResponseBase
from django.shortcuts import get_object_or_404
from ninja import Router
from pydantic import BeforeValidator

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.api_errors import NotFound, ValidationError
from lncrawler_api.errors import UnavailableForLegalReasons
from lncrawler_api.models import Novel, NovelFromSource, WeeklySourceView
from lncrawler_api.models.source_helpers import resolve_output_path
from lncrawler_api.pagination import Page, page_of, page_size_of, paginate_items
from lncrawler_api.payloads.chapters import ChapterPayload
from lncrawler_api.routers.downloader import _job
from lncrawler_api.schemas.novels import NovelDetail
from lncrawler_api.schemas.reading_lists import ChapterCard, ReadingHistoryDetail
from lncrawler_api.schemas.sources import (
    ChapterCardSourceChaptersExtrasPage,
    ChapterContent,
    EpubPrepare,
    GalleryImage,
    GalleryImageSourceGalleryExtrasPage,
    SourceDetail,
    SourceVoteSummary,
    VolumeSummary,
    VoteOnSourceInputRequest,
    drf_vote_body_shape,
)
from lncrawler_api.serializers.sources_serializers import (
    NovelChaptersBySourceQuerySerializer,
    SourceDetailQuerySerializer,
    SourceDetailSerializer,
    SourceEpubQuerySerializer,
)
from lncrawler_api.services.epub_service import (
    cached_epub,
    enqueue_epub_job,
    has_downloadable_chapters,
)
from lncrawler_api.services.sources import (
    ArrayLength,
    ChapterUnavailable,
    VirtualList,
    cast_source_vote,
    has_volumes,
)
from lncrawler_api.utils.bot_detection import is_bot_request
from lncrawler_api.utils.chapter_access import display_number
from lncrawler_api.utils.chapter_label import get_labeler
from lncrawler_api.utils.ip_utils import get_client_ip
from lncrawler_api.utils.media_utils import build_media_url
from lncrawler_api.utils.novel_resolution import (
    get_chapter_or_404,
    get_source_or_404,
    resolve_novel_slug,
)
from lncrawler_api.utils.query_helpers import novel_queryset, sources_queryset

router = Router()

_PAGE_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "page",
            "schema": {"type": "integer"},
            "description": "1-based page number.",
        },
        {
            "in": "query",
            "name": "page_size",
            "schema": {"type": "integer"},
            "description": "Items per page (endpoint max).",
        },
    ]
}

_LANGUAGES_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "languages",
            "schema": {"type": "array", "items": {"type": "string"}},
        }
    ]
}

_CHAPTERS_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "around",
            "schema": {
                "type": "integer",
                "maximum": 9223372036854775807,
                "minimum": 1,
                "format": "int64",
            },
        },
        *_PAGE_PARAMETERS["parameters"],
        {"in": "query", "name": "search", "schema": {"type": "string", "default": ""}},
    ]
}


class _ViewerRequest:
    """The real request with ``user`` swapped for the serializer viewer.

    ``NovelSerializer`` reads its viewer from ``context["request"]``;
    under token auth ``request.user`` is still anonymous, so swap in
    the authenticated user (or an anonymous one) exactly like the
    imports router does.
    """

    def __init__(self, request: HttpRequest, user: Any) -> None:
        self._request = request
        self.user = user

    def __getattr__(self, name: str) -> Any:
        return getattr(self._request, name)


def _current_user(request: HttpRequest) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    return cast("CustomUser | None", request_user(request))


def _chapter_card(chapter: Any) -> ChapterCard:
    """One chapter row as the card payload."""
    return ChapterCard(**ChapterPayload().build(chapter))


def _source_detail(payload: Mapping[str, Any]) -> SourceDetail:
    """Shape the DRF detail payload into the Ninja schema, key order kept."""
    latest = payload["latest_available_chapter"]
    first = payload["first_available_chapter"]
    history = payload["reading_history"]
    volumes = payload["volumes"]
    return SourceDetail(
        id=payload["id"],
        title=payload["title"],
        source_url=payload["source_url"],
        source_name=payload["source_name"],
        source_slug=payload["source_slug"],
        edition=payload["edition"],
        authors=payload["authors"],
        tags=payload["tags"],
        genres=payload["genres"],
        work_type=payload["work_type"],
        translation_type=payload["translation_type"],
        language=payload["language"],
        synopsis=payload["synopsis"],
        has_crawler=payload["has_crawler"],
        chapters_count=payload["chapters_count"],
        available_chapters_count=payload["available_chapters_count"],
        volumes=[VolumeSummary(**volume) for volume in volumes]
        if volumes is not None
        else None,
        last_chapter_update=payload["last_chapter_update"],
        upvotes=payload["upvotes"],
        downvotes=payload["downvotes"],
        vote_score=payload["vote_score"],
        user_vote=payload["user_vote"],
        novel_id=payload["novel_id"],
        novel_slug=payload["novel_slug"],
        novel_title=payload["novel_title"],
        cover_url=payload["cover_url"],
        latest_available_chapter=ChapterCard(**latest) if latest is not None else None,
        first_available_chapter=ChapterCard(**first) if first is not None else None,
        reading_history=ReadingHistoryDetail(**history)
        if history is not None
        else None,
        overview_url=payload["overview_url"],
        novelupdates_url=payload["novelupdates_url"],
        status=payload["status"],
        editors=payload["editors"],
        translators=payload["translators"],
        alternative_titles=payload["alternative_titles"],
        original_publisher=payload["original_publisher"],
        english_publisher=payload["english_publisher"],
        is_adult=payload["is_adult"],
        adult_tags=payload["adult_tags"],
        novel=NovelDetail(**payload["novel"]),
    )


@router.get(
    "novels/{slug:novel_slug}/{slug:source_slug}/",
    response=SourceDetail,
    operation_id="get_source_detail",
    url_name="source_detail",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_LANGUAGES_PARAMETERS,
)
def source_detail(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> SourceDetail:
    """Get details for a specific novel source"""
    viewer = _current_user(request)
    novel = resolve_novel_slug(novel_slug)
    # Resolve every field the serializer reads (chapters, volumes, viewer vote
    # and reading history) in the initial queryset instead of one fallback
    # query per field.
    source = get_object_or_404(
        sources_queryset("detail", ip=get_client_ip(request), user=viewer).filter(
            novel=novel
        ),
        source_slug=source_slug,
    )

    query_serializer = SourceDetailQuerySerializer(data=request.GET)
    if not query_serializer.is_valid():
        raise ValidationError(query_serializer.errors)
    # Embed the novel detail so the source page renders the novel sections
    # (rating, bookmark, similar novels, reading lists, other sources) from
    # this one response instead of a second request. Nested sources use the
    # lightweight summary profile.
    novel_detail = novel_queryset(
        Novel.objects.filter(pk=novel.pk),
        viewer,
        profile="detail",
        ip=get_client_ip(request),
    ).get()
    serializer = SourceDetailSerializer(
        source,
        context={
            "request": _ViewerRequest(request, viewer or AnonymousUser()),
            "languages": query_serializer.validated_data["languages"],
            "novel": novel_detail,
        },
    )
    return _source_detail(serializer.data)


@router.post(
    "novels/{slug:novel_slug}/{slug:source_slug}/vote/",
    response=SourceVoteSummary,
    operation_id="novels_vote_create",
    url_name="vote_source",
    tags=["novels"],
    auth=OptionalAuth(),
)
def vote_source(
    request: HttpRequest,
    novel_slug: str,
    source_slug: str,
    payload: Annotated[
        VoteOnSourceInputRequest,
        BeforeValidator(drf_vote_body_shape),
    ],
) -> SourceVoteSummary:
    """Upvote or downvote a specific novel source"""
    # DRF order: body validation first (Ninja parses the payload before
    # this view runs), then the novel/source lookup.
    vote_type = payload.vote_type.value

    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    client_ip = get_client_ip(request)

    if not client_ip:
        raise ValidationError("Could not determine your IP address.")

    upvotes, downvotes, vote_score = cast_source_vote(source, client_ip, vote_type)
    return SourceVoteSummary(
        upvotes=upvotes,
        downvotes=downvotes,
        vote_score=vote_score,
        user_vote=vote_type,
    )


@router.get(
    "novels/{slug:novel_slug}/{slug:source_slug}/chapters/",
    response=ChapterCardSourceChaptersExtrasPage,
    operation_id="novels_chapters_retrieve",
    url_name="novel_chapters_by_source",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_CHAPTERS_PARAMETERS,
)
def novel_chapters_by_source(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> Page[ChapterCard]:
    """Get all chapters for a specific novel source using slugs with pagination"""
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)

    query_serializer = NovelChaptersBySourceQuerySerializer(data=request.GET)
    if not query_serializer.is_valid():
        raise ValidationError(query_serializer.errors)
    validated = query_serializer.validated_data
    search = validated["search"]
    around = validated.get("around")

    chapters = source.chapters.order_by("chapter_id")  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    if search:
        chapters = chapters.filter(
            Q(title__icontains=search) | Q(chapter_id__icontains=search)
        )

    # The stored count of all the source's chapters (services/chapter_stats),
    # not a COUNT over the list; a search counts its filtered queryset instead.
    total_count = None if search else source.chapters_count
    requested_page = page_of(request)
    page_number = None
    if requested_page is None and around is not None and not search:
        # One indexed count of the chapters up to `around`; the page is the one
        # holding the last of them. `page_size_of` validates `page_size`
        # like the paginator (400 on an unparsable or out-of-range value).
        page_size = page_size_of(request, 100, 500)
        upto = source.chapters.filter(chapter_id__lte=around).count()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        page_number = max(1, -(-upto // page_size))
    served_page = page_number if page_number is not None else (requested_page or 1)

    overview_rel = source.overview_picture_path

    page = paginate_items(
        request,
        chapters,
        page_size=100,
        max_page_size=500,
        count=total_count,
        page=page_number,
    )
    return page.to_page(
        ChapterCardSourceChaptersExtrasPage,
        results=[_chapter_card(chapter) for chapter in page.items],
        extras={
            "page": served_page,
            "novel_id": str(novel.id),
            "novel_title": source.title,
            "novel_slug": novel.slug,
            "source_id": str(source.id),
            "source_name": source.external_source.source_name,
            "source_slug": source.source_slug,
            "is_dmca": novel.is_dmca,
            "has_volumes": has_volumes(source),
            "source_overview_image_url": (
                build_media_url(overview_rel)
                if overview_rel is not None
                and os.path.exists(resolve_output_path(overview_rel) or "")
                else None
            ),
        },
    )


@router.get(
    "novels/{slug:novel_slug}/{slug:source_slug}/chapter/{int:chapter_number}/",
    response=ChapterContent,
    operation_id="novels_chapter_retrieve",
    url_name="chapter_content_by_number",
    tags=["novels"],
    auth=OptionalAuth(),
)
def chapter_content_by_number(
    request: HttpRequest, novel_slug: str, source_slug: str, chapter_number: int
) -> ChapterContent:
    """Get content for a specific chapter by its number"""
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    chapter = get_chapter_or_404(source, chapter_number)
    # Attach the already-loaded parents so the payload does not re-query them
    source.novel = novel
    chapter.novel_from_source = source

    if novel.is_dmca:
        raise UnavailableForLegalReasons(
            "This work is unavailable due to a DMCA takedown request."
        )

    if not chapter.has_content:
        # Return the neighbouring *available* chapters so the reader can show a
        # "chapter unavailable" interstitial with working next/prev navigation.
        payload = ChapterPayload(profile="unavailable").build(chapter)
        raise ChapterUnavailable("Chapter unavailable.", context=payload)

    # Increment views for the source (also updates its all-time projection)
    WeeklySourceView.increment_for_source(source, is_bot=is_bot_request(request))

    return ChapterContent(**ChapterPayload(profile="content").build(chapter))


@router.get(
    "novels/{slug:novel_slug}/{slug:source_slug}/gallery/",
    response=GalleryImageSourceGalleryExtrasPage,
    operation_id="novels_gallery_retrieve",
    url_name="source_image_gallery",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def source_image_gallery(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> Page[GalleryImage]:
    """Get all images from a specific source for gallery display"""
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)

    # Get chapters with images
    chapters_with_images = (
        source.chapters.exclude(images=[])  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        .order_by("chapter_id")
        # Chapter rows rather than a values_list: the label shows the number readers see
        # ``only`` keeps the query to the four columns it needs.
        .only("chapter_id", "title", "images", "number")
    )

    # Check if there are any images available
    overview_rel = source.overview_picture_path
    has_overview = overview_rel is not None and os.path.exists(
        resolve_output_path(overview_rel) or ""
    )
    total_raw = chapters_with_images.aggregate(total=Sum(ArrayLength("images")))[
        "total"
    ]
    total_images = int(total_raw or 0)
    if has_overview:
        total_images += 1
    if total_images == 0:
        raise NotFound("No images found for this source")

    # The flattened list (overview pseudo-item, then chapter images) is
    # generated per slice: rows are streamed, so a source with tens of
    # thousands of images never lands in memory all at once.
    # A source without a source_path has no folder on disk, so none of its
    # images can be shown.
    image_dir = (
        resolve_output_path(source.source_path, "images")
        if source.source_path
        else None
    )
    labeler = get_labeler(source.language)

    def produce(start: int, end: int) -> list[dict[str, Any]]:
        image_data: list[dict[str, Any]] = []
        index = 0

        # Add the overview image if it exists
        if has_overview:
            if start <= index < end:
                image_data.append(
                    {
                        "chapter_id": 0,  # Special ID for overview
                        "chapter_display_title": "Novel Overview",
                        "image_url": build_media_url(source.overview_picture_path),
                        "image_name": "overview.png",
                    }
                )
            index += 1

        # Add chapter images, expanding only the slice for this page.
        for chapter in chapters_with_images.iterator(chunk_size=500):
            for image_name in chapter.images:
                if index >= end:
                    break
                # Skip files removed from disk so the gallery never links to a 404.
                # ponytail: total_images stays DB-derived, so a page can show gaps;
                # scan the directory if an exact count ever matters.
                if (
                    index >= start
                    and image_dir
                    and os.path.exists(os.path.join(image_dir, image_name))
                ):
                    image_data.append(
                        {
                            "chapter_id": chapter.chapter_id,
                            "chapter_display_title": labeler.label(
                                chapter.title, display_number(chapter)
                            ),
                            "image_url": build_media_url(
                                f"{source.source_path}/images/{image_name}"
                            ),
                            "image_name": image_name,
                        }
                    )
                index += 1
            if index >= end:
                break
        return image_data

    page = paginate_items(
        request,
        VirtualList(total_images, produce),
        page_size=20,
        max_page_size=100,
        count=total_images,
    )
    return page.to_page(
        GalleryImageSourceGalleryExtrasPage,
        results=[GalleryImage(**item) for item in page.items],
        extras={
            "novel_id": str(novel.id),
            "novel_title": source.title,
            "novel_slug": novel.slug,
            "source_id": str(source.id),
            "source_name": source.external_source.source_name,
            "source_slug": source.source_slug,
        },
    )


_VOLUME_PARAMETERS = {
    "parameters": [
        {"in": "query", "name": "volume", "schema": {"type": "integer"}},
    ]
}

# The 200 is the book itself, a binary body Ninja cannot derive from a return
# type; the 202 (EpubPrepare) is the view's declared response.
_DOWNLOAD_PARAMETERS = {
    **_VOLUME_PARAMETERS,
    "responses": {
        200: {
            "description": "",
            "content": {
                "application/epub+zip": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
}


def _epub_request(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> tuple[NovelFromSource, int | None]:
    """Resolve the source and ``?volume=`` of an EPUB request.

    DRF's order is kept: the novel and source 404s, then the DMCA 451, then the
    query validation (400), then the volume lookup (404).
    """
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)

    if novel.is_dmca:
        raise UnavailableForLegalReasons(
            "This work is unavailable due to a DMCA takedown request."
        )

    query_serializer = SourceEpubQuerySerializer(data=request.GET)
    if not query_serializer.is_valid():
        raise ValidationError(query_serializer.errors)
    volume = query_serializer.validated_data.get("volume")
    if volume is not None and not source.volumes.filter(volume_id=volume).exists():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        raise NotFound("Volume not found for this source.")
    return source, volume


def _epub_pending(
    source: NovelFromSource, volume: int | None, request: HttpRequest
) -> tuple[int, EpubPrepare]:
    """Queue (or reuse) the epub build job and return the 202 payload."""
    if not has_downloadable_chapters(source, volume):
        raise NotFound("No downloadable chapters found for this selection.")
    job = enqueue_epub_job(source, volume, user=_current_user(request))
    return 202, EpubPrepare(state="pending", job=_job(job))


@router.get(
    "novels/{slug:novel_slug}/{slug:source_slug}/download/",
    response={202: EpubPrepare},
    operation_id="download_source_epub",
    url_name="download_source_epub",
    # Empty crawler snapshots render as {} (as DRF did), not as all-null objects.
    exclude_unset=True,
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_DOWNLOAD_PARAMETERS,
)
def download_source_epub(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> HttpResponseBase | tuple[int, EpubPrepare]:
    """Download the source as an EPUB. Pass ?volume=N for a single volume,
    omit it for the full novel. If the cached book is fresh it is returned
    directly; otherwise a background build is queued and 202 is returned.
    Clients should call prepare_source_epub and poll the job first.
    """
    source, volume = _epub_request(request, novel_slug, source_slug)

    cached = cached_epub(source, volume)
    if cached is None:
        return _epub_pending(source, volume, request)

    path, filename = cached
    response = FileResponse(
        open(path, "rb"),  # noqa: SIM115 -- FileResponse owns and closes the file handle
        content_type="application/epub+zip",
        as_attachment=True,
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@router.post(
    "novels/{slug:novel_slug}/{slug:source_slug}/download/prepare/",
    response={200: EpubPrepare, 202: EpubPrepare},
    operation_id="prepare_source_epub",
    url_name="prepare_source_epub",
    exclude_unset=True,
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_VOLUME_PARAMETERS,
)
def prepare_source_epub(
    request: HttpRequest, novel_slug: str, source_slug: str
) -> tuple[int, EpubPrepare]:
    """Make sure the EPUB for this source (or ?volume=N) is ready.
    200 {"state": "ready"} when the cache is fresh, otherwise
    202 {"state": "pending", "job": {...}} with a queued build job to poll.
    """
    source, volume = _epub_request(request, novel_slug, source_slug)

    if cached_epub(source, volume) is not None:
        return 200, EpubPrepare(state="ready", job=None)
    return _epub_pending(source, volume, request)
