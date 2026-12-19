"""Downloader jobs (search/download lifecycle) as Django Ninja operations.

Ported wholesale from DRF (``views/downloader_views.py``) so no part of
the resource is split across frameworks. Operation ids, tags, url names,
descriptions, response shapes and error bodies are pinned to the DRF
originals; see ``api_project.ninja_api`` for the shared auth/error glue
and ``lncrawler_api.pagination`` for the shared envelope.

Auth: every operation is optional-auth (DRF's default ``AllowAny`` with
the requesting user read opportunistically): anonymous proceeds, a
present-but-invalid token still 401s, session writes still get the CSRF
check. Status/results/cancel keep DRF's exact behaviour of not checking
ownership beyond the job lookup -- any caller who knows a job id can
read or cancel it.
"""

import json
from typing import Annotated, Any, cast
from uuid import UUID

from django.http import HttpRequest
from ninja import Body, Router

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.api_errors import ValidationError
from lncrawler_api.models import Job as JobModel
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.core import (
    Job,
    JobStatusEnum,
    JobTypeEnum,
)
from lncrawler_api.schemas.downloader import (
    DownloadResults,
    DownloadStatus,
    JobPage,
    SearchResults,
    SearchStatus,
    StartDirectDownloadInputRequest,
    StartDownloadInputRequest,
    StartSearchInputRequest,
)
from lncrawler_api.services import DownloaderService
from lncrawler_api.services.downloader_service import JobNotFound

router = Router()

# page/page_size are declared for the schema only (see paginate_items):
# Ninja must not validate them, or pydantic would rewrite the strict
# 400 texts the shared paginator owns. Types/descriptions match the
# old spectacular PAGE_PARAMETERS exactly. ``active``/``job_type`` join
# them here (also schema-only): the router parses them from
# ``request.GET`` itself so repeated params keep the last value and the
# DRF ChoiceField/BooleanField texts stay verbatim.
_LIST_JOB_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "active",
            "schema": {"type": "boolean", "default": False},
        },
        {
            "in": "query",
            "name": "job_type",
            "schema": {
                "enum": ["search", "download", "epub", "verify"],
                "type": "string",
                "minLength": 1,
            },
            "description": (
                "* `search` - Search\n* `download` - Download\n"
                "* `epub` - EPUB\n* `verify` - Verify"
            ),
        },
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

_JOB_TYPE_VALUES = ("search", "download", "epub", "verify")
# DRF BooleanField's string vocabularies (compared lower-cased); an
# empty value reads as false, as the old query serializer had it.
_TRUE_VALUES = {"1", "true", "t", "y", "yes", "on"}
_FALSE_VALUES = {"0", "false", "f", "n", "no", "off", ""}


def _current_user(request: HttpRequest) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    return cast("CustomUser | None", request_user(request))


# DRF's snapshot serializers emitted a stored None as null (their
# to_representation skips the field's own conversion for None) and
# coerced scalars through the field type: CharField str(),
# IntegerField int(), BooleanField's vocabularies (then bool()).
# (True/1 and False/0/0.0 hash alike, so one entry covers them.)
_SNAPSHOT_TRUE_VALUES: set[Any] = {"t", "y", "yes", "true", "on", "1", 1}
_SNAPSHOT_FALSE_VALUES: set[Any] = {"f", "n", "no", "false", "off", "0", 0}


def _snapshot_char(value: Any) -> Any:
    return None if value is None else str(value)


def _snapshot_int(value: Any) -> Any:
    return None if value is None else int(value)


def _snapshot_bool(value: Any) -> Any:
    if value is None:
        return None
    lowered = value.lower() if isinstance(value, str) else value
    try:
        if lowered in _SNAPSHOT_TRUE_VALUES:
            return True
        if lowered in _SNAPSHOT_FALSE_VALUES:
            return False
    except TypeError:
        pass
    return bool(value)


def _search_source(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    kwargs: dict[str, Any] = {}
    if "index" in data:
        kwargs["index"] = _snapshot_int(data["index"])
    for key in ("url", "info", "cover"):
        if key in data:
            kwargs[key] = _snapshot_char(data[key])
    if "added" in data:
        kwargs["added"] = _snapshot_bool(data["added"])
    return kwargs


def _search_group(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    kwargs: dict[str, Any] = {}
    if "index" in data:
        kwargs["index"] = _snapshot_int(data["index"])
    if "title" in data:
        kwargs["title"] = _snapshot_char(data["title"])
    if "sources" in data:
        if data["sources"] is None:
            kwargs["sources"] = None
        elif isinstance(data["sources"], list):
            kwargs["sources"] = [_search_source(s) for s in data["sources"]]
    return kwargs


def _job_search_results(data: Any) -> dict[str, Any] | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        return {}
    kwargs: dict[str, Any] = {}
    for key in (
        "status",
        "novel_url",
        "source_key",
        "sweep_date",
        "scorecard_path",
        "verdict",
    ):
        if key in data:
            kwargs[key] = _snapshot_char(data[key])
    for key in ("partial", "direct_novel"):
        if key in data:
            kwargs[key] = _snapshot_bool(data[key])
    if "results" in data:
        if data["results"] is None:
            kwargs["results"] = None
        elif isinstance(data["results"], list):
            kwargs["results"] = [_search_group(g) for g in data["results"]]
    return kwargs


def _selected_novel(data: Any) -> dict[str, Any] | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        return {}
    kwargs: dict[str, Any] = {}
    for key in ("title", "url", "folder"):
        if key in data:
            kwargs[key] = _snapshot_char(data[key])
    for key in ("volumes", "chapters"):
        if key in data:
            kwargs[key] = _snapshot_int(data[key])
    return kwargs


def _reject_non_object_body(request: HttpRequest) -> None:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    start_download's body is optional, so Ninja silently falls back to
    the defaults for ``[]``/``"x"``/``123``/``null``/``true``; DRF
    rejected them before any lookup. A blank body keeps the defaults.
    Malformed JSON never reaches here (Ninja parses it up front).
    """
    raw = request.body or b""
    if not raw.strip():
        return
    try:
        parsed = json.loads(raw)
    except ValueError:
        return
    if isinstance(parsed, dict):
        return
    message = f"Invalid data. Expected a dictionary, but got {type(parsed).__name__}."
    raise ValidationError({"non_field_errors": [message]}, code="invalid")


def _job(job: JobModel) -> dict[str, Any]:
    # Plain dicts, not Job instances: ninja re-validates a nested Schema at every
    # level it passes through (DjangoGetter), so a page of jobs was validated
    # several times over. The dict is validated once, by to_page or by Ninja.
    return {
        "id": job.id,
        "status": JobStatusEnum(job.status),
        "status_display": job.get_status_display(),
        "job_type": JobTypeEnum(job.job_type),
        "query": job.query,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "progress": job.progress,
        "total_items": job.total_items,
        "progress_unit": job.progress_unit,
        "progress_percentage": job.get_progress_percentage(),
        "search_results": _job_search_results(job.search_results),
        "selected_novel": _selected_novel(job.selected_novel),
        "output_path": job.output_path,
        "output_files": job.output_files,
        "error_message": job.error_message,
        "import_message": job.import_message,
    }


def _search_status(job: JobModel) -> SearchStatus:
    results = (job.search_results or {}).get("results") or []
    return SearchStatus(
        status=JobStatusEnum(job.status),
        status_display=job.get_status_display(),
        query=job.query,
        search_completed=job.status == JobModel.STATUS_SEARCH_COMPLETED,
        progress=job.progress,
        total_items=job.total_items,
        progress_percentage=job.get_progress_percentage(),
        has_results=job.search_results is not None and len(job.search_results) > 0,
        result_count=sum(len(novel.get("sources") or []) for novel in results),
        error=job.error_message,
    )


def _download_status(job: JobModel) -> dict[str, Any]:
    return {
        "job_status": job.status,
        "status_display": job.get_status_display(),
        "download_completed": job.status == JobModel.STATUS_DOWNLOAD_COMPLETED,
        "progress": job.progress,
        "total_chapters": job.total_items,
        "total_items": job.total_items,
        "progress_unit": job.progress_unit,
        "progress_percentage": job.get_progress_percentage(),
        "selected_novel": _selected_novel(job.selected_novel),
    }


@router.post(
    "downloader/search/start/",
    response={201: Job},
    operation_id="downloader_search_start_create",
    url_name="start_search",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def start_search(
    request: HttpRequest, payload: StartSearchInputRequest
) -> tuple[int, dict[str, Any]]:
    """Start a novel search"""
    job = DownloaderService.start_search(payload.query, user=_current_user(request))
    return 201, _job(job)


@router.get(
    "downloader/search/status/{uuid:job_id}/",
    response=SearchStatus,
    operation_id="downloader_search_status_retrieve",
    url_name="get_search_status",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def get_search_status(request: HttpRequest, job_id: UUID) -> SearchStatus:
    """Get the status of a search job"""
    return _search_status(DownloaderService.get_search_status(job_id))


@router.get(
    "downloader/search/results/{uuid:job_id}/",
    response=SearchResults,
    operation_id="downloader_search_results_retrieve",
    url_name="get_search_results",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def get_search_results(request: HttpRequest, job_id: UUID) -> dict[str, Any]:
    """Get the results of a search job"""
    data = DownloaderService.get_search_results(job_id) or {}
    return {
        "results": [_search_group(group) for group in data.get("results") or []],
        "is_partial": bool(data.get("partial", False)),
    }


@router.post(
    "downloader/download/start/{uuid:job_id}/",
    response={201: Job},
    operation_id="downloader_download_start_create",
    url_name="start_download",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def start_download(
    request: HttpRequest,
    job_id: UUID,
    payload: Annotated[
        StartDownloadInputRequest,
        Body(default_factory=StartDownloadInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> tuple[int, dict[str, Any]]:
    """Start downloading a novel"""
    _reject_non_object_body(request)
    # Always use JSON format and download all chapters
    job = DownloaderService.start_download(
        job_id,
        novel_index=payload.novel_index,
        source_index=payload.source_index,
        user=_current_user(request),
        novel_url=payload.novel_url or None,
    )
    return 201, _job(job)


@router.post(
    "downloader/download/start-direct/",
    response={201: Job},
    operation_id="downloader_download_start_direct_create",
    url_name="start_direct_download",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def start_direct_download(
    request: HttpRequest, payload: StartDirectDownloadInputRequest
) -> tuple[int, dict[str, Any]]:
    """Start downloading a novel directly from URL"""
    job = DownloaderService.start_direct_download(
        payload.novel_url, user=_current_user(request)
    )
    return 201, _job(job)


@router.get(
    "downloader/download/status/{uuid:job_id}/",
    response=DownloadStatus,
    operation_id="downloader_download_status_retrieve",
    url_name="get_download_status",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def get_download_status(request: HttpRequest, job_id: UUID) -> dict[str, Any]:
    """Get the status of a download job"""
    return _download_status(DownloaderService.get_download_status(job_id))


@router.get(
    "downloader/download/results/{uuid:job_id}/",
    response=DownloadResults,
    operation_id="downloader_download_results_retrieve",
    url_name="get_download_results",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def get_download_results(request: HttpRequest, job_id: UUID) -> dict[str, Any]:
    """Get the results of a download job"""
    data = DownloaderService.get_download_results(job_id)
    return {
        "output_path": data.get("output_path"),
        "output_files": data.get("output_files"),
        "selected_novel": _selected_novel(data.get("selected_novel")),
        "output_slug": data.get("output_slug"),
        # The DRF serializer emitted this null when the service omitted it.
        "import_message": data.get("import_message"),
    }


@router.post(
    "downloader/jobs/cancel/{uuid:job_id}/",
    response={204: None},
    operation_id="downloader_jobs_cancel_create",
    url_name="cancel_job",
    tags=["downloader"],
    auth=OptionalAuth(),
)
def cancel_job(request: HttpRequest, job_id: UUID) -> tuple[int, None]:
    """Cancel a running job"""
    DownloaderService.cancel_job(job_id)
    return 204, None


@router.get(
    "downloader/jobs/",
    response=JobPage,
    operation_id="list_jobs",
    url_name="list_jobs",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
    openapi_extra=_LIST_JOB_PARAMETERS,
)
def list_jobs(request: HttpRequest) -> Page[Job]:
    """List jobs. Pass ?active=1 to only get queued/running jobs, ?job_type=download to only get downloads."""
    # DRF validated both fields in one pass: report every bad key at once.
    errors: dict[str, list[str]] = {}
    job_type = request.GET.get("job_type")
    if job_type and job_type not in _JOB_TYPE_VALUES:
        errors["job_type"] = [f'"{job_type}" is not a valid choice.']
    active_raw = request.GET.get("active")
    if active_raw is None:
        active = False
    elif active_raw.lower() in _TRUE_VALUES:
        active = True
    elif active_raw.lower() in _FALSE_VALUES:
        active = False
    else:
        active = False
        errors["active"] = ["Must be a valid boolean."]
    if errors:
        raise ValidationError(errors)

    # EPUB builds are polled per book by the frontend, not listed here.
    jobs = JobModel.objects.exclude(job_type=JobModel.JOB_TYPE_EPUB)
    if job_type:
        jobs = jobs.filter(job_type=job_type)
    if active:
        jobs = jobs.filter(
            status__in=[
                JobModel.STATUS_CREATED,
                JobModel.STATUS_SEARCHING,
                JobModel.STATUS_DOWNLOADING,
            ]
        )
    jobs = jobs.order_by("-created_at")
    page = paginate_items(request, jobs, page_size=20, max_page_size=100)
    return page.to_page(JobPage, results=[_job(job) for job in page.items])


@router.get(
    "downloader/jobs/{uuid:job_id}/",
    response=Job,
    operation_id="get_job",
    url_name="job_details",
    tags=["downloader"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def job_details(request: HttpRequest, job_id: UUID) -> dict[str, Any]:
    """Get details of a specific job"""
    try:
        job = JobModel.objects.get(id=job_id)
    except JobModel.DoesNotExist:
        raise JobNotFound(f"Job with ID {job_id} not found") from None
    return _job(job)
