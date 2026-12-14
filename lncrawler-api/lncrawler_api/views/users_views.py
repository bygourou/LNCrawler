from collections.abc import Collection, Iterable, Sequence
from typing import Any, cast, overload
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import (
    Case,
    Count,
    F,
    IntegerField,
    Max,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    When,
)
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.errors import ConflictError
from lncrawler_api.models.novels_models import Novel, NovelRating, NovelSimilarity
from lncrawler_api.models.sources_models import NovelFromSource
from lncrawler_api.models.users_models import (
    LibraryFolder,
    NovelBookmark,
    ReaderSettingsSlot,
    ReadingHistory,
)
from lncrawler_api.pagination import PAGE_PARAMETERS, page_serializer, paginate
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingHistorySerializer,
)
from lncrawler_api.serializers.users_serializers import (
    LibraryExtrasSerializer,
    LibraryFolderInputSerializer,
    LibraryFolderSerializer,
    LibraryQuerySerializer,
    NovelBookmarkSerializer,
    ReaderSettingsSlotSerializer,
    ReaderSettingsSlotSummarySerializer,
    ReaderSettingsWriteSerializer,
    ReadingHistoryListItemSerializer,
    ReorderLibraryItemInputSerializer,
    SaveReadingPositionInputSerializer,
    SearchUsersQuerySerializer,
    UpdateLibraryItemInputSerializer,
    UserSerializer,
    reader_settings_slot_data,
)
from lncrawler_api.services.reading_history import set_reading_position
from lncrawler_api.utils import resolve_novel_slug
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.utils.novel_resolution import get_chapter_or_404, get_source_or_404
from lncrawler_api.utils.query_helpers import (
    adult_allowed,
    exclude_adult,
    most_viewed_novel_ids,
    novel_queryset,
)

ensure_crawler_on_path()


class RevisionConflict(ConflictError):
    """A reader-settings save whose base revision is stale; context is the current slot."""

    code = "revision_conflict"


def _folder_count_annotation(allow_adult: bool) -> Count:
    """Count a folder's bookmarks, hiding adult novels unless allowed.

    Counts on the stored ``Novel.is_adult``, one novel per bookmark.
    """
    if allow_adult:
        return Count("bookmarks")
    return Count(
        "bookmarks",
        filter=Q(bookmarks__novel__is_adult=False),
        distinct=True,
    )


def _delete_owned(
    model: type[Any],
    not_found_message: str,
    **lookup: Any,
) -> Response:
    """Delete the ``model`` row matching ``lookup``, or raise 404 with ``not_found_message``."""
    try:
        model.objects.get(**lookup).delete()
    except model.DoesNotExist:
        raise NotFound(not_found_message) from None
    return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    request=None,
    responses={
        200: NovelBookmarkSerializer,
        201: NovelBookmarkSerializer,
    },
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_novel_bookmark(request: Request, novel_slug: str) -> Response:
    """
    Bookmark a novel for the authenticated user.
    """
    novel = resolve_novel_slug(novel_slug)
    try:
        bookmark, created = NovelBookmark.objects.get_or_create(
            user=cast(CustomUser, request.user), novel=novel
        )
    except IntegrityError:
        bookmark = NovelBookmark.objects.get(
            user=cast(CustomUser, request.user), novel=novel
        )
        created = False

    if created:
        last_position = (
            NovelBookmark.objects.filter(user=cast(CustomUser, request.user))
            .exclude(pk=bookmark.pk)
            .aggregate(max_position=Max("position"))["max_position"]
        )
        bookmark.position = (last_position + 1) if last_position is not None else 0
        bookmark.save(update_fields=["position"])
        return Response(
            NovelBookmarkSerializer(bookmark).data,
            status=status.HTTP_201_CREATED,
        )
    return Response(NovelBookmarkSerializer(bookmark).data)


@extend_schema(responses={204: None})
@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def remove_novel_bookmark(request: Request, novel_slug: str) -> Response:
    """
    Remove a novel bookmark for the authenticated user.
    """
    novel = resolve_novel_slug(novel_slug)
    return _delete_owned(
        NovelBookmark,
        "Bookmark not found",
        user=cast(CustomUser, request.user),
        novel=novel,
    )


@extend_schema(
    parameters=[LibraryQuerySerializer, *PAGE_PARAMETERS],
    responses=page_serializer(
        NovelSerializer,
        extra=LibraryExtrasSerializer,
        profile="library",
    ),
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_bookmarked_novels(request: Request) -> Response:
    """
    List the authenticated user's library (bookmarks) with folders, custom
    order, notes and the user's own ratings.
    """
    return _library_response(
        cast(CustomUser, request.user),
        request.user,
        request,
        show_notes=True,
        show_ratings=True,
        with_progress=True,
        include_recommendations=True,
    )


class _LibraryNovels(Sequence[Novel]):
    """A user's bookmarks as library-ready novels, in bookmark order.

    The paginator slices this sequence, so each page (or the whole list,
    unpaginated) is resolved to prefetched novels in one query instead of
    fetching every novel up front; ``count`` stays a plain COUNT."""

    def __init__(
        self,
        bookmarks: QuerySet[NovelBookmark, NovelBookmark],
        viewer: Any,
        with_progress: bool,
        viewer_bookmarked_ids: set[UUID],
    ) -> None:
        self._bookmarks = bookmarks
        self._viewer = viewer
        self._with_progress = with_progress
        self._viewer_bookmarked_ids = viewer_bookmarked_ids

    def __len__(self) -> int:
        return self._bookmarks.count()

    @overload
    def __getitem__(self, index: int) -> Novel: ...
    @overload
    def __getitem__(self, index: slice) -> list[Novel]: ...
    def __getitem__(self, index: int | slice) -> Novel | list[Novel]:
        if isinstance(index, slice):
            return self._novels_for(list(self._bookmarks[index]))
        page = self._novels_for(list(self._bookmarks[index : index + 1]))
        if not page:
            raise IndexError(index)
        return page[0]

    def _novels_for(self, page_bookmarks: list[NovelBookmark]) -> list[Novel]:
        novels_by_id = {
            novel.id: novel
            for novel in novel_queryset(
                Novel.objects.filter(
                    id__in=[bookmark.novel_id for bookmark in page_bookmarks]
                ),
                self._viewer if self._with_progress else None,
                profile="library",
            )
        }
        novels = []
        for bookmark in page_bookmarks:
            novel = novels_by_id[bookmark.novel_id]
            cast(Any, novel).library_bookmark = bookmark
            # The private list is the owner's own bookmarks, so each item is bookmarked; the public
            # mirror shows the viewer's bookmark state.
            cast(Any, novel).user_bookmarks = (
                [True]
                if self._with_progress or novel.id in self._viewer_bookmarked_ids
                else []
            )
            novels.append(novel)
        return novels


def _library_response(
    owner: CustomUser,
    viewer: CustomUser | Any,
    request: Request,
    show_notes: bool,
    show_ratings: bool,
    with_progress: bool,
    include_recommendations: bool = False,
) -> Response:
    """
    Build the shared library payload for both the owner's library and the
    public profile mirror. `owner` owns the bookmarks; `viewer` is who is
    asking (may be anonymous).

    With sort=custom the whole set is returned unpaginated so drag & drop can
    reorder it; other sort modes paginate.
    """
    query_serializer = LibraryQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    query = query_serializer.validated_data
    search: str = query["search"]
    folder_param: str | UUID = query["folder"]
    sort: str = query["sort"]
    if sort == "rating" and not show_ratings:
        sort = "custom"
    bookmarks = NovelBookmark.objects.filter(user=owner)
    bookmarks = exclude_adult(bookmarks, viewer, "novel__")
    allow_adult = adult_allowed(viewer)

    if folder_param == "unfiled":
        bookmarks = bookmarks.filter(folder__isnull=True)
    elif isinstance(folder_param, UUID):
        bookmarks = bookmarks.filter(folder_id=folder_param)

    if search:
        bookmarks = bookmarks.filter(
            Q(novel__sources__title__icontains=search)
            | Q(novel__sources__authors__name__icontains=search)
        ).distinct()

    owner_rating = Subquery(
        NovelRating.objects.filter(novel=OuterRef("novel_id"), user=owner).values(
            "rating"
        )[:1],
        output_field=IntegerField(),
    )
    bookmarks = bookmarks.select_related("folder").annotate(owner_rating=owner_rating)

    if sort == "title":
        bookmarks = bookmarks.order_by("novel__slug")
    elif sort == "date_added":
        bookmarks = bookmarks.order_by("-created_at")
    elif sort == "rating" and show_ratings:
        bookmarks = bookmarks.order_by(
            F("owner_rating").desc(nulls_last=True), "novel__slug"
        )
    else:
        sort = "custom"
        bookmarks = bookmarks.order_by("position", "-created_at")

    folder_qs = LibraryFolder.objects.filter(user=owner)
    folder_qs = folder_qs.annotate(count=_folder_count_annotation(allow_adult))
    folders = folder_qs

    # Resolve the viewer's own bookmark status up front so the serializer's
    # `is_bookmarked` never runs a query per row. The private list skips it: every item is bookmarked.
    viewer_bookmarked_ids: set[UUID] = set()
    if not with_progress and getattr(viewer, "is_authenticated", False):
        viewer_bookmarked_ids = set(
            NovelBookmark.objects.filter(user=viewer).values_list("novel_id", flat=True)
        )

    extras: dict[str, Any] = {"folders": folders, "sort": sort}
    languages = query["languages"]
    if include_recommendations:
        # Seeds are the owner's bookmarks, most recently read first (then newest
        # bookmark). The full list is passed; get_novel_recommendations caps it.
        bookmark_seeds = (
            NovelBookmark.objects.filter(user=owner)
            .annotate(
                read_at=Subquery(
                    ReadingHistory.objects.filter(
                        user=owner, novel=OuterRef("novel")
                    ).values("last_read_at")[:1]
                )
            )
            .order_by(F("read_at").desc(nulls_last=True), "-created_at")
            .values_list("novel_id", flat=True)
        )
        recommendations = get_novel_recommendations(
            owner,
            list(bookmark_seeds),
            viewer,
            languages=languages,
        )
        extras["recommendations"] = recommendations
    return paginate(
        request,
        _LibraryNovels(bookmarks, viewer, with_progress, viewer_bookmarked_ids),
        NovelSerializer,
        profile="library",
        context={"show_notes": show_notes, "show_ratings": show_ratings},
        page_size=24,
        max_page_size=100,
        extra=LibraryExtrasSerializer(
            extras, context={"request": request, "languages": languages}
        ),
        unpaginated=sort == "custom",
    )


@extend_schema(methods=["GET"], responses={200: LibraryFolderSerializer(many=True)})
@extend_schema(
    methods=["POST"],
    request=LibraryFolderInputSerializer,
    responses={201: LibraryFolderSerializer},
)
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def library_folders(request: Request) -> Response:
    """List or create the authenticated user's library folders."""
    if request.method == "POST":
        serializer = LibraryFolderInputSerializer(
            data=request.data, context={"user": request.user}
        )
        serializer.is_valid(raise_exception=True)
        folder = LibraryFolder.objects.create(
            user=cast(CustomUser, request.user),
            name=serializer.validated_data["name"],
        )
        return Response(
            LibraryFolderSerializer(folder).data, status=status.HTTP_201_CREATED
        )

    folders = LibraryFolder.objects.filter(
        user=cast(CustomUser, request.user)
    ).annotate(count=_folder_count_annotation(adult_allowed(request.user)))
    return Response(LibraryFolderSerializer(folders, many=True).data)


@extend_schema(methods=["DELETE"], responses={204: None})
@extend_schema(
    methods=["PUT"],
    request=LibraryFolderInputSerializer,
    responses={200: LibraryFolderSerializer},
)
@api_view(["PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def library_folder_detail(request: Request, folder_id: UUID) -> Response:
    """Rename or delete one of the authenticated user's library folders."""
    folder = get_object_or_404(
        LibraryFolder, id=folder_id, user=cast(CustomUser, request.user)
    )

    if request.method == "DELETE":
        folder.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = LibraryFolderInputSerializer(
        data=request.data,
        context={"user": request.user, "exclude_pk": folder.pk},
    )
    serializer.is_valid(raise_exception=True)
    folder.name = serializer.validated_data["name"]
    folder.save(update_fields=["name"])
    folder = (
        LibraryFolder.objects.filter(pk=folder.pk)
        .annotate(count=_folder_count_annotation(adult_allowed(request.user)))
        .get()
    )
    return Response(LibraryFolderSerializer(folder).data)


@extend_schema(
    request=UpdateLibraryItemInputSerializer,
    responses={200: NovelBookmarkSerializer},
)
@api_view(["PATCH", "PUT"])
@permission_classes([IsAuthenticated])
def update_library_item(request: Request, bookmark_id: UUID) -> Response:
    """Update the note and/or folder of one of the user's library items."""
    bookmark = get_object_or_404(
        NovelBookmark, id=bookmark_id, user=cast(CustomUser, request.user)
    )

    serializer = UpdateLibraryItemInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if "note" in data:
        bookmark.note = data["note"]
    if "folder" in data:
        folder_id = data["folder"]
        if folder_id is None:
            bookmark.folder = None
        else:
            bookmark.folder = get_object_or_404(
                LibraryFolder, id=folder_id, user=cast(CustomUser, request.user)
            )
    bookmark.save()

    return Response(NovelBookmarkSerializer(bookmark).data)


@extend_schema(
    request=ReorderLibraryItemInputSerializer(many=True),
    responses={204: None},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def reorder_library(request: Request) -> Response:
    """Persist a global custom order for the user's library items."""
    serializer = ReorderLibraryItemInputSerializer(data=request.data, many=True)
    serializer.is_valid(raise_exception=True)
    entries: list[dict[str, Any]] = serializer.validated_data

    by_id = {
        bookmark.id: bookmark
        for bookmark in NovelBookmark.objects.filter(
            user=cast(CustomUser, request.user)
        )
    }
    updated = []
    seen: set[UUID] = set()
    for entry in entries:
        bookmark_id: UUID = entry["id"]
        if bookmark_id in seen or bookmark_id not in by_id:
            raise ValidationError("Unknown or duplicate bookmark id in reorder.")
        seen.add(bookmark_id)
        bookmark = by_id[bookmark_id]
        bookmark.position = entry["position"]
        updated.append(bookmark)

    if updated:
        NovelBookmark.objects.bulk_update(updated, ["position"])
    return Response(status=status.HTTP_204_NO_CONTENT)


RECOMMENDATION_MAX_SEEDS = 30
SEED_HALF_LIFE = 10


def get_novel_recommendations(
    user: Any,
    seed_novel_ids: Iterable[UUID],
    viewer: Any = None,
    max_recommendations: int = 12,
    exclude_ids: Iterable[UUID] | None = None,
    languages: Collection[str] | None = None,
) -> QuerySet[Novel] | list[Novel]:
    """
    Generate novel recommendations from a set of seed novels.

    The seeds are the novels whose similarities drive the suggestions
    (bookmarks for the library, the last few read novels for the home page),
    ordered most relevant first. Only the first ``RECOMMENDATION_MAX_SEEDS``
    are used, and each one's weight halves every ``SEED_HALF_LIFE`` positions.
    ``exclude_ids``, defaulting to the seeds themselves, is removed from the
    results so already-seen novels are not recommended. ``languages``, when
    set, restricts both the similarity and the popular top-up to novels
    available in those content languages. All calculations happen at the DB
    level.
    """
    seed_novel_ids = list(seed_novel_ids)
    if not seed_novel_ids:
        return []

    # ``viewer`` is who will see the recommendations (adult pref + bookmark
    # prefetch); defaults to the seed owner for the self-view.
    viewer = viewer if viewer is not None else user

    excluded = set(seed_novel_ids)
    if exclude_ids is not None:
        excluded.update(exclude_ids)

    language_filter = Q()
    if languages:
        language_filter = Q(
            to_novel__in=NovelFromSource.objects.filter(language__in=languages).values(
                "novel"
            )
        )

    seed_weight = {
        novel_id: 0.5 ** (position / SEED_HALF_LIFE)
        for position, novel_id in enumerate(seed_novel_ids[:RECOMMENDATION_MAX_SEEDS])
    }

    # Score each candidate in Python as a weighted sum of similarities, so the
    # similarity magnitude counts and several seeds agreeing still add up.
    # The row count is at most 30 seeds x 12 neighbours, so this stays cheap.
    similar_qs = (
        NovelSimilarity.objects.filter(from_novel_id__in=list(seed_weight))
        .exclude(to_novel_id__in=excluded)
        .filter(to_novel__is_dmca=False)
        .filter(similarity__gt=0)  # zero-padded rows linger until the next rebuild
        .filter(language_filter)
    )
    similar_qs = exclude_adult(similar_qs, viewer, "to_novel__")
    score: dict[UUID, float] = {}
    best: dict[UUID, float] = {}
    for from_id, to_id, similarity in similar_qs.values_list(
        "from_novel_id", "to_novel_id", "similarity"
    ):
        score[to_id] = score.get(to_id, 0.0) + seed_weight[from_id] * similarity
        best[to_id] = max(best.get(to_id, similarity), similarity)
    recommended_ids = sorted(score, key=lambda to_id: (-score[to_id], -best[to_id]))[
        :max_recommendations
    ]

    # If we need more recommendations, add popular novels
    if len(recommended_ids) < max_recommendations:
        needed = max_recommendations - len(recommended_ids)
        excluded_ids = list(excluded) + recommended_ids

        # Popular novels in a single query, from the rank_total_views projection
        popular_novels = Novel.objects.all()
        if languages:
            popular_novels = popular_novels.filter(
                id__in=NovelFromSource.objects.filter(language__in=languages).values(
                    "novel"
                )
            )
        recommended_ids.extend(
            most_viewed_novel_ids(
                viewer,
                needed,
                exclude_ids=excluded_ids,
                novels=popular_novels,
            )
        )

    # Now fetch all novels in a single query, preserving order efficiently
    preserved_order = Case(
        *[When(pk=pk, then=pos) for pos, pk in enumerate(recommended_ids)],
        output_field=IntegerField(),
    )

    recommendations = novel_queryset(
        Novel.objects.filter(pk__in=recommended_ids).order_by(preserved_order),
        viewer,
        languages=languages,
    )

    return recommendations


def _history_rows(user: CustomUser) -> QuerySet[ReadingHistory]:
    """The viewer's reading entries, newest first."""
    return exclude_adult(
        ReadingHistory.objects.filter(user=user), user, "novel__"
    ).order_by("-last_read_at", "pk")


@extend_schema(
    parameters=[*PAGE_PARAMETERS],
    responses=page_serializer(ReadingHistoryListItemSerializer),
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_reading_history(request: Request) -> Response:
    """
    The authenticated user's reading history, newest first. Any ``?kind=`` value is ignored.
    An item is a novel card with ``kind`` and ``at`` (last read).
    """
    user = cast(CustomUser, request.user)
    rows = _history_rows(user).prefetch_related(
        Prefetch(
            "novel",
            queryset=novel_queryset(Novel.objects.all(), user),
            to_attr="history_card_novel",
        )
    )
    return paginate(
        request,
        rows,
        ReadingHistoryListItemSerializer,
        page_size=20,
        max_page_size=50,
    )


@extend_schema(responses={204: None})
@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_reading_history(request: Request, history_id: UUID) -> Response:
    """
    Delete a reading history entry for the authenticated user.
    """
    return _delete_owned(
        ReadingHistory,
        "Reading history entry not found",
        id=history_id,
        user=cast(CustomUser, request.user),
    )


@extend_schema(
    request=SaveReadingPositionInputSerializer,
    responses={200: ReadingHistorySerializer(profile="detail")},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def save_reading_position(
    request: Request, novel_slug: str, source_slug: str, chapter_number: int
) -> Response:
    """
    Save where the authenticated user is in a chapter: ``{"progress": 0 to 1}``, 0 the top and 1 the end.
    This can move back, so a reader may return to an earlier chapter.
    A chapter without content is 409.
    """
    input_serializer = SaveReadingPositionInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    progress: float = input_serializer.validated_data["progress"]

    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    chapter = get_chapter_or_404(source, chapter_number)
    if not chapter.has_content:
        raise ConflictError("This chapter has no content to read.")

    reading_history = set_reading_position(
        cast(CustomUser, request.user), novel, source, chapter, progress
    )
    serializer = ReadingHistorySerializer(
        reading_history, profile="detail", context={"request": request}
    )
    return Response(serializer.data)


@extend_schema(
    parameters=[SearchUsersQuerySerializer],
    responses={200: UserSerializer(many=True, profile="compact")},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def search_users(request: Request) -> Response:
    """
    Search users by username (case-insensitive), for adding list collaborators.
    """
    query_serializer = SearchUsersQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    query: str = query_serializer.validated_data["q"]
    if len(query) < 2:
        empty = UserSerializer(
            [], many=True, context={"request": request}, profile="compact"
        )
        return Response(empty.data)
    users = (
        get_user_model()
        .objects.filter(username__icontains=query, discoverable=True)
        .exclude(pk=cast(CustomUser, request.user).pk)
        .order_by("username")[:20]
    )
    serializer = UserSerializer(
        users, many=True, context={"request": request}, profile="compact"
    )
    return Response(serializer.data)


READER_SETTINGS_SLOTS = {choice for choice, _ in ReaderSettingsSlot.SLOT_CHOICES}


@extend_schema(
    operation_id="list_reader_settings",
    responses={200: ReaderSettingsSlotSummarySerializer(many=True)},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_reader_settings(request: Request) -> Response:
    """
    The device types the user has saved reader settings for, without the settings themselves.
    """
    slots = ReaderSettingsSlot.objects.filter(
        user=cast(CustomUser, request.user)
    ).order_by("slot")
    return Response(ReaderSettingsSlotSummarySerializer(slots, many=True).data)


@extend_schema(
    methods=["GET"],
    operation_id="get_reader_settings_slot",
    responses={200: ReaderSettingsSlotSerializer},
)
@extend_schema(
    methods=["PUT"],
    operation_id="update_reader_settings_slot",
    request=ReaderSettingsWriteSerializer,
    responses={200: ReaderSettingsSlotSerializer},
)
@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated])
def reader_settings_slot(request: Request, slot: str) -> Response:
    """
    GET: the saved reader settings for one device type, or 404.
    PUT: saves them. The write must start from the current revision (`base_revision`),
    or from null when nothing is saved yet; otherwise 409 with the current copy,
    so a device can never overwrite settings it has not seen.
    """
    if slot not in READER_SETTINGS_SLOTS:
        raise NotFound("Unknown device type.")

    if request.method == "GET":
        saved = get_object_or_404(
            ReaderSettingsSlot, user=cast(CustomUser, request.user), slot=slot
        )
        return Response(ReaderSettingsSlotSerializer(saved).data)

    serializer = ReaderSettingsWriteSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    payload = serializer.validated_data
    base_revision = payload["base_revision"]

    try:
        with transaction.atomic():
            saved_slot = (
                ReaderSettingsSlot.objects.select_for_update()
                .filter(user=cast(CustomUser, request.user), slot=slot)
                .first()
            )
            if saved_slot is None:
                if base_revision is not None:
                    raise RevisionConflict(
                        "Settings changed on the server.",
                        context={"revision": None},
                    )
                saved_slot = ReaderSettingsSlot.objects.create(
                    user=cast(CustomUser, request.user),
                    slot=slot,
                    data=payload["data"],
                    schema_version=payload["schema_version"],
                    revision=1,
                )
            elif base_revision != saved_slot.revision:
                raise RevisionConflict(
                    "Settings changed on the server.",
                    context=reader_settings_slot_data(saved_slot),
                )
            else:
                saved_slot.data = payload["data"]
                saved_slot.schema_version = payload["schema_version"]
                saved_slot.revision += 1
                saved_slot.save(
                    update_fields=["data", "schema_version", "revision", "updated_at"]
                )
    except IntegrityError:
        # Another first save for this device type landed at the same time
        current = ReaderSettingsSlot.objects.get(
            user=cast(CustomUser, request.user), slot=slot
        )
        raise RevisionConflict(
            "Settings changed on the server.",
            context=reader_settings_slot_data(current),
        )

    return Response(ReaderSettingsSlotSerializer(saved_slot).data)
