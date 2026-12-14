import os
from collections.abc import Callable, Sequence
from typing import Any, cast, overload

from django.db.models import Count, Func, IntegerField, Max, Min, Q, Sum
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.errors import NotFoundError, UnavailableForLegalReasons
from lncrawler_api.models import Novel, NovelFromSource, SourceVote, WeeklySourceView
from lncrawler_api.models.source_helpers import resolve_output_path
from lncrawler_api.pagination import (
    PAGE_PARAMETERS,
    page_of,
    page_serializer,
    page_size_of,
    paginate,
)
from lncrawler_api.serializers import ChapterSerializer
from lncrawler_api.serializers.sources_serializers import (
    EpubPrepareSerializer,
    GalleryImageSerializer,
    NovelChaptersBySourceQuerySerializer,
    SourceChaptersExtrasSerializer,
    SourceDetailQuerySerializer,
    SourceDetailSerializer,
    SourceEpubQuerySerializer,
    SourceGalleryExtrasSerializer,
    SourceVoteSummarySerializer,
    VoteOnSourceInputSerializer,
)
from lncrawler_api.services.epub_service import (
    cached_epub,
    enqueue_epub_job,
    has_downloadable_chapters,
)
from lncrawler_api.utils import build_media_url, get_client_ip, resolve_novel_slug
from lncrawler_api.utils.bot_detection import is_bot_request
from lncrawler_api.utils.chapter_access import display_number
from lncrawler_api.utils.chapter_label import get_labeler
from lncrawler_api.utils.novel_resolution import get_chapter_or_404, get_source_or_404
from lncrawler_api.utils.query_helpers import novel_queryset, sources_queryset


class ArrayLength(Func):
    """Postgres array length (Django has no built-in array Length)."""

    function = "CARDINALITY"
    arity = 1
    output_field = IntegerField()  # ty: ignore[incompatible-mutable-override] -- Django Func subclasses declare output_field as a class attribute (same pattern as db_functions)


class ChapterUnavailable(NotFoundError):
    """A chapter exists but has no content; context is the unavailable-chapter payload."""

    code = "chapter_unavailable"


class _VirtualList(Sequence[dict[str, Any]]):
    """A flattened list generated slice by slice, for the gallery.

    ``produce(start, stop)`` builds the items of one slice (scanning only as
    far as ``stop``), so a page never materializes the whole list. The
    paginator only ever slices; single-index access is provided for the
    ``Sequence`` contract.
    """

    def __init__(
        self, total: int, produce: Callable[[int, int], list[dict[str, Any]]]
    ) -> None:
        self._total = total
        self._produce = produce

    def __len__(self) -> int:
        return self._total

    @overload
    def __getitem__(self, index: int) -> dict[str, Any]: ...

    @overload
    def __getitem__(self, index: slice) -> list[dict[str, Any]]: ...

    def __getitem__(self, index: int | slice) -> dict[str, Any] | list[dict[str, Any]]:
        if isinstance(index, slice):
            start, stop, step = index.indices(self._total)
            if step == 1:
                return self._produce(start, stop)
            items: list[dict[str, Any]] = []
            for position in range(start, stop, step):
                items.extend(self._produce(position, position + 1))
            return items
        if index < 0:
            index += self._total
        if not 0 <= index < self._total:
            raise IndexError(index)
        produced = self._produce(index, index + 1)
        if not produced:
            raise IndexError(index)
        return produced[0]


def _has_volumes(source: NovelFromSource) -> bool:
    """Whether the chapters span more than one volume or name one: the volume headings of the chapter list."""
    # Two volumes differ exactly when the lowest and the highest volume differ. One query for both checks.
    counts = source.chapters.aggregate(  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        first_volume=Min("volume"),
        last_volume=Max("volume"),
        named=Count("pk", filter=Q(volume_title__isnull=False) & ~Q(volume_title="")),
    )
    return bool(counts["first_volume"] != counts["last_volume"] or counts["named"] > 0)


@extend_schema(
    operation_id="get_source_detail",
    parameters=[SourceDetailQuerySerializer],
    responses={200: SourceDetailSerializer},
)
@api_view(["GET"])
def source_detail(request: Request, novel_slug: str, source_slug: str) -> Response:
    """
    Get details for a specific novel source
    """
    novel = resolve_novel_slug(novel_slug)
    # Resolve every field the serializer reads (chapters, volumes, viewer vote
    # and reading history) in the initial queryset instead of one fallback
    # query per field.
    source = get_object_or_404(
        sources_queryset("detail", ip=get_client_ip(request), user=request.user).filter(
            novel=novel
        ),
        source_slug=source_slug,
    )

    query_serializer = SourceDetailQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    # Embed the novel detail so the source page renders the novel sections
    # (rating, bookmark, similar novels, reading lists, other sources) from
    # this one response instead of a second request. Nested sources use the
    # lightweight summary profile.
    novel = novel_queryset(
        Novel.objects.filter(pk=novel.pk),
        request.user,
        profile="detail",
        ip=get_client_ip(request),
    ).get()
    serializer = SourceDetailSerializer(
        source,
        context={
            "request": request,
            "languages": query_serializer.validated_data["languages"],
            "novel": novel,
        },
    )

    return Response(serializer.data)


@extend_schema(
    request=VoteOnSourceInputSerializer, responses={200: SourceVoteSummarySerializer}
)
@api_view(["POST"])
def vote_source(request: Request, novel_slug: str, source_slug: str) -> Response:
    """
    Upvote or downvote a specific novel source
    """
    input_serializer = VoteOnSourceInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    vote_type = input_serializer.validated_data["vote_type"]

    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    client_ip = get_client_ip(request)

    if not client_ip:
        raise ValidationError("Could not determine your IP address.")

    # Create or update the vote
    SourceVote.objects.update_or_create(
        source=source, ip_address=client_ip, defaults={"vote_type": vote_type}
    )

    # Get the updated vote counts
    source.refresh_from_db()

    # Return updated vote counts
    return Response(
        SourceVoteSummarySerializer(
            {
                "upvotes": source.upvotes,
                "downvotes": source.downvotes,
                "vote_score": source.vote_score,
                "user_vote": vote_type,
            }
        ).data
    )


@extend_schema(
    parameters=[NovelChaptersBySourceQuerySerializer, *PAGE_PARAMETERS],
    responses={
        200: page_serializer(ChapterSerializer, extra=SourceChaptersExtrasSerializer)
    },
)
@api_view(["GET"])
def novel_chapters_by_source(
    request: Request, novel_slug: str, source_slug: str
) -> Response:
    """
    Get all chapters for a specific novel source using slugs with pagination
    """
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)

    query_serializer = NovelChaptersBySourceQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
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

    return paginate(
        request,
        chapters,
        ChapterSerializer,
        page_size=100,
        max_page_size=500,
        count=total_count,
        page=page_number,
        extra=SourceChaptersExtrasSerializer(
            {
                "page": served_page,
                "novel_id": str(novel.id),
                "novel_title": source.title,
                "novel_slug": novel.slug,
                "source_id": str(source.id),
                "source_name": source.external_source.source_name,
                "source_slug": source.source_slug,
                "is_dmca": novel.is_dmca,
                "has_volumes": _has_volumes(source),
                "source_overview_image_url": (
                    build_media_url(overview_rel)
                    if overview_rel is not None
                    and os.path.exists(resolve_output_path(overview_rel) or "")
                    else None
                ),
            }
        ),
    )


@extend_schema(responses={200: ChapterSerializer(profile="content")})
@api_view(["GET"])
def chapter_content_by_number(
    request: Request, novel_slug: str, source_slug: str, chapter_number: int
) -> Response:
    """
    Get content for a specific chapter by its number
    """
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    chapter = get_chapter_or_404(source, chapter_number)
    # Attach the already-loaded parents so the serializer does not re-query them
    source.novel = novel
    chapter.novel_from_source = source

    if novel.is_dmca:
        raise UnavailableForLegalReasons(
            "This work is unavailable due to a DMCA takedown request."
        )

    if not chapter.has_content:
        # Return the neighbouring *available* chapters so the reader can show a
        # "chapter unavailable" interstitial with working next/prev navigation.
        serializer = ChapterSerializer(chapter, profile="unavailable")
        raise ChapterUnavailable("Chapter unavailable.", context=dict(serializer.data))

    # Increment views for the source (also updates its all-time projection)
    WeeklySourceView.increment_for_source(source, is_bot=is_bot_request(request))

    serializer = ChapterSerializer(chapter, profile="content")
    return Response(serializer.data)


@extend_schema(
    parameters=PAGE_PARAMETERS,
    responses={
        200: page_serializer(
            GalleryImageSerializer, extra=SourceGalleryExtrasSerializer
        )
    },
)
@api_view(["GET"])
def source_image_gallery(
    request: Request, novel_slug: str, source_slug: str
) -> Response:
    """
    Get all images from a specific source for gallery display
    """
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

    return paginate(
        request,
        _VirtualList(total_images, produce),
        GalleryImageSerializer,
        page_size=20,
        max_page_size=100,
        count=total_images,
        extra=SourceGalleryExtrasSerializer(
            {
                "novel_id": str(novel.id),
                "novel_title": source.title,
                "novel_slug": novel.slug,
                "source_id": str(source.id),
                "source_name": source.external_source.source_name,
                "source_slug": source.source_slug,
            }
        ),
    )


def _resolve_epub_request(
    request: Request, novel_slug: str, source_slug: str
) -> tuple[NovelFromSource, int | None]:
    """Validate an EPUB request. Returns (source, volume); raises on any problem."""
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)

    if novel.is_dmca:
        raise UnavailableForLegalReasons(
            "This work is unavailable due to a DMCA takedown request."
        )

    query_serializer = SourceEpubQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    volume = query_serializer.validated_data.get("volume")
    if volume is not None and not source.volumes.filter(volume_id=volume).exists():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        raise NotFound("Volume not found for this source.")

    return source, volume


def _epub_pending_response(
    source: NovelFromSource, volume: int | None, request: Request
) -> Response:
    """Queue (or reuse) the epub build job and return the 202 payload."""
    if not has_downloadable_chapters(source, volume):
        raise NotFound("No downloadable chapters found for this selection.")
    user = (
        cast("CustomUser | None", request.user)
        if request.user.is_authenticated
        else None
    )
    job = enqueue_epub_job(source, volume, user=user)
    return Response(
        EpubPrepareSerializer({"state": "pending", "job": job}).data,
        status=status.HTTP_202_ACCEPTED,
    )


@extend_schema(
    operation_id="download_source_epub",
    parameters=[SourceEpubQuerySerializer],
    responses={
        (200, "application/epub+zip"): OpenApiTypes.BINARY,
        202: EpubPrepareSerializer,
    },
)
@api_view(["GET"])
def download_source_epub(
    request: Request, novel_slug: str, source_slug: str
) -> FileResponse | Response:
    """
    Download the source as an EPUB. Pass ?volume=N for a single volume,
    omit it for the full novel. If the cached book is fresh it is returned
    directly; otherwise a background build is queued and 202 is returned.
    Clients should call prepare_source_epub and poll the job first.
    """
    source, volume = _resolve_epub_request(request, novel_slug, source_slug)

    cached = cached_epub(source, volume)
    if cached is None:
        return _epub_pending_response(source, volume, request)

    path, filename = cached
    response = FileResponse(
        open(path, "rb"),  # noqa: SIM115 -- FileResponse owns and closes the file handle
        content_type="application/epub+zip",
        as_attachment=True,
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@extend_schema(
    operation_id="prepare_source_epub",
    request=None,
    parameters=[SourceEpubQuerySerializer],
    responses={200: EpubPrepareSerializer, 202: EpubPrepareSerializer},
)
@api_view(["POST"])
def prepare_source_epub(
    request: Request, novel_slug: str, source_slug: str
) -> Response:
    """
    Make sure the EPUB for this source (or ?volume=N) is ready.
    200 {"state": "ready"} when the cache is fresh, otherwise
    202 {"state": "pending", "job": {...}} with a queued build job to poll.
    """
    source, volume = _resolve_epub_request(request, novel_slug, source_slug)

    if cached_epub(source, volume) is not None:
        return Response(
            EpubPrepareSerializer({"state": "ready", "job": None}).data,
            status=status.HTTP_200_OK,
        )
    return _epub_pending_response(source, volume, request)
