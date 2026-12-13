from uuid import UUID

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from auth_app.models import CustomUser
from lncrawler_api.models import Job
from lncrawler_api.pagination import paginate
from lncrawler_api.serializers.downloader_serializers import (
    DownloadResultsSerializer,
    DownloadStatusSerializer,
    JobSerializer,
    ListJobsQuerySerializer,
    SearchResultsSerializer,
    SearchStatusSerializer,
    StartDirectDownloadInputSerializer,
    StartDownloadInputSerializer,
    StartSearchInputSerializer,
)
from lncrawler_api.services import DownloaderService
from lncrawler_api.services.downloader_service import JobNotFound


def _current_user(request: Request) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    user = request.user
    return user if user.is_authenticated else None  # ty: ignore[invalid-explicit-return] -- ty resolves AUTH_USER_MODEL as AbstractBaseUser; django-stubs (mypy) resolves it to CustomUser


@api_view(["POST"])
def start_search(request: Request) -> Response:
    """Start a novel search"""
    serializer = StartSearchInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    query = serializer.validated_data["query"]

    job = DownloaderService.start_search(query, user=_current_user(request))

    return Response(JobSerializer(job).data, status=status.HTTP_201_CREATED)


@api_view(["GET"])
def get_search_status(request: Request, job_id: UUID) -> Response:
    """Get the status of a search job"""
    return Response(
        SearchStatusSerializer(DownloaderService.get_search_status(job_id)).data
    )


@api_view(["GET"])
def get_search_results(request: Request, job_id: UUID) -> Response:
    """Get the results of a search job"""
    data = DownloaderService.get_search_results(job_id) or {}
    return Response(
        SearchResultsSerializer(
            {
                "results": data.get("results") or [],
                "is_partial": bool(data.get("partial", False)),
            }
        ).data
    )


@api_view(["POST"])
def start_download(request: Request, job_id: UUID) -> Response:
    """Start downloading a novel"""
    serializer = StartDownloadInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    novel_index = serializer.validated_data["novel_index"]
    source_index = serializer.validated_data["source_index"]
    novel_url = serializer.validated_data.get("novel_url") or None

    # Always use JSON format and download all chapters
    job = DownloaderService.start_download(
        job_id,
        novel_index=novel_index,
        source_index=source_index,
        user=_current_user(request),
        novel_url=novel_url,
    )

    return Response(JobSerializer(job).data, status=status.HTTP_201_CREATED)


@api_view(["GET"])
def get_download_status(request: Request, job_id: UUID) -> Response:
    """Get the status of a download job"""
    return Response(
        DownloadStatusSerializer(DownloaderService.get_download_status(job_id)).data
    )


@api_view(["GET"])
def get_download_results(request: Request, job_id: UUID) -> Response:
    """Get the results of a download job"""
    return Response(
        DownloadResultsSerializer(DownloaderService.get_download_results(job_id)).data
    )


@api_view(["POST"])
def cancel_job(request: Request, job_id: UUID) -> Response:
    """Cancel a running job"""
    DownloaderService.cancel_job(job_id)
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["GET"])
def list_jobs(request: Request) -> Response:
    """List jobs. Pass ?active=1 to only get queued/running jobs, ?job_type=download to only get downloads."""
    serializer = ListJobsQuerySerializer(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    # EPUB builds are polled per book by the frontend, not listed here.
    jobs = Job.objects.exclude(job_type=Job.JOB_TYPE_EPUB)
    if serializer.validated_data.get("job_type"):
        jobs = jobs.filter(job_type=serializer.validated_data["job_type"])
    if serializer.validated_data["active"]:
        jobs = jobs.filter(
            status__in=[
                Job.STATUS_CREATED,
                Job.STATUS_SEARCHING,
                Job.STATUS_DOWNLOADING,
            ]
        )
    jobs = jobs.order_by("-created_at")
    return paginate(request, jobs, JobSerializer, page_size=20, max_page_size=100)


@api_view(["GET"])
def job_details(request: Request, job_id: UUID) -> Response:
    """Get details of a specific job"""
    try:
        job = Job.objects.get(id=job_id)
    except Job.DoesNotExist:
        raise JobNotFound(f"Job with ID {job_id} not found") from None
    return Response(JobSerializer(job).data)


@api_view(["POST"])
def start_direct_download(request: Request) -> Response:
    """Start downloading a novel directly from URL"""
    serializer = StartDirectDownloadInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    novel_url = serializer.validated_data["novel_url"]

    job = DownloaderService.start_direct_download(
        novel_url, user=_current_user(request)
    )
    return Response(JobSerializer(job).data, status=status.HTTP_201_CREATED)
