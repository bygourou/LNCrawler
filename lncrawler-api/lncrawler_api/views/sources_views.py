"""EPUB download/prepare for a source (still DRF; ported after sources).

The source detail, chapter, chapter-list, gallery and vote operations
live in ``lncrawler_api/routers/sources.py`` (Django Ninja). The EPUB
pair stays here untouched: a dual binary/202 response the Ninja port
handles in a later step.
"""

from typing import cast

from django.http import FileResponse
from drf_spectacular.types import OpenApiTypes
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.errors import UnavailableForLegalReasons
from lncrawler_api.models import NovelFromSource
from lncrawler_api.serializers.sources_serializers import (
    EpubPrepareSerializer,
    SourceEpubQuerySerializer,
)
from lncrawler_api.services.epub_service import (
    cached_epub,
    enqueue_epub_job,
    has_downloadable_chapters,
)
from lncrawler_api.utils import resolve_novel_slug
from lncrawler_api.utils.novel_resolution import get_source_or_404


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
    tags=["novels"],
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
    tags=["novels"],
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
