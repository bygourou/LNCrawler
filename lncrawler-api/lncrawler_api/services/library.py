"""Library domain logic shared by the Ninja router and the DRF profile tab.

Everything the old ``views/users_views.py`` library endpoints did --
the bookmark list query (filters, ordering, extras), bookmark
add/remove, item updates, the custom reorder, reader-settings saves --
lives here framework-free; ``routers/library.py`` shapes payloads and
the still-DRF public profile library tab keeps calling
``_library_response`` in ``users_views``, which is now a thin adapter
over :func:`library_page_data`. Validation replays the DRF input
serializers' exact texts (the request-shape half lives in
``schemas.library`` where pydantic can carry it).
"""

import json
import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast, overload
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import (
    Case,
    Count,
    F,
    IntegerField,
    Max,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    When,
)
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import NotFound, ValidationError

from auth_app.models import CustomUser
from lncrawler_api.errors import ConflictError
from lncrawler_api.languages import SUPPORTED_LANGUAGES_SET, normalize_language
from lncrawler_api.models.novels_models import Novel, NovelRating, NovelSimilarity
from lncrawler_api.models.sources_models import NovelFromSource
from lncrawler_api.models.users_models import (
    LibraryFolder,
    NovelBookmark,
    ReaderSettingsSlot,
    ReadingHistory,
)
from lncrawler_api.schemas._drf_compat import DRF_INT_MAX
from lncrawler_api.utils import resolve_novel_slug
from lncrawler_api.utils.query_helpers import (
    adult_allowed,
    exclude_adult,
    most_viewed_novel_ids,
    novel_queryset,
)

LIBRARY_SORTS: list[str] = ["custom", "title", "date_added", "rating"]


def folder_count_annotation(allow_adult: bool) -> Count:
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


def _check_char_validators(value: str) -> str:
    # DRF CharField appends ProhibitNullCharactersValidator then
    # ProhibitSurrogateCharactersValidator (in that order).
    if "\x00" in value:
        raise ValueError("Null characters are not allowed.")
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError(f"Surrogate characters are not allowed: U+{ord(char):X}.")
    return value


@dataclass(frozen=True)
class LibraryQuery:
    """Validated ``LibraryQuerySerializer`` data (without page/page_size)."""

    search: str
    folder: str | UUID
    sort: str
    languages: list[str]


def parse_library_query(params: Mapping[str, Any]) -> LibraryQuery:
    """Replay ``LibraryQuerySerializer`` against the query params.

    ``params`` is a ``QueryDict`` (Django ``request.GET`` / DRF
    ``query_params``): the last repeated value wins, and ``languages``
    reads every repeated occurrence. An exactly-blank optional value
    falls back to the field default, as DRF's empty-value handling did;
    a whitespace-only folder is the CharField blank error (see the
    contract tests). All field errors are collected, in declared
    field order, like the serializer did.
    """
    errors: dict[str, list[str]] = {}

    def _last(name: str) -> str | None:
        value = params.get(name)
        return None if value is None else str(value)

    raw_search = _last("search")
    if raw_search is None:
        search = ""
    else:
        search = raw_search.strip()
        try:
            _check_char_validators(search)
        except ValueError as exc:
            errors["search"] = [str(exc)]

    raw_folder = _last("folder")
    folder: str | UUID = "all"
    if raw_folder not in (None, ""):
        trimmed_folder = raw_folder.strip()
        if not trimmed_folder:
            errors["folder"] = ["This field may not be blank."]
        else:
            try:
                _check_char_validators(trimmed_folder)
            except ValueError as exc:
                errors["folder"] = [str(exc)]
            else:
                if trimmed_folder in ("all", "unfiled"):
                    folder = trimmed_folder
                else:
                    try:
                        folder = UUID(trimmed_folder)
                    except ValueError:
                        errors["folder"] = [
                            "folder must be 'all', 'unfiled' or a folder id."
                        ]

    raw_sort = _last("sort")
    sort = "custom"
    if raw_sort not in (None, ""):
        if raw_sort in LIBRARY_SORTS:
            sort = raw_sort
        else:
            errors["sort"] = [f'"{raw_sort}" is not a valid choice.']

    languages: list[str] = []
    getlist = getattr(params, "getlist", None)
    raw_languages: list[Any] = (
        list(getlist("languages"))
        if getlist is not None and "languages" in params
        else ([params["languages"]] if "languages" in params else [])
    )
    for value in raw_languages:
        for part in str(value).split(","):
            code = normalize_language(part)
            if not code:
                continue
            try:
                _check_char_validators(code)
            except ValueError as exc:
                errors.setdefault("languages", []).append(str(exc))
                break
            if code not in SUPPORTED_LANGUAGES_SET:
                errors.setdefault("languages", []).append(
                    f"Unsupported language: {code}."
                )
                break
            if code not in languages:
                languages.append(code)
        if "languages" in errors:
            break

    if errors:
        raise ValidationError(errors)
    return LibraryQuery(search=search, folder=folder, sort=sort, languages=languages)


class LibraryNovels(Sequence[Novel]):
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


@dataclass(frozen=True)
class LibraryPageData:
    """One library list, resolved: the sliceable sequence plus the extras."""

    novels: LibraryNovels
    sort: str
    folders: Sequence[LibraryFolder]
    recommendations: QuerySet[Novel] | list[Novel] | None
    languages: list[str]


def library_page_data(
    owner: CustomUser,
    viewer: CustomUser | Any,
    query: LibraryQuery,
    *,
    show_ratings: bool,
    with_progress: bool,
    include_recommendations: bool = False,
) -> LibraryPageData:
    """The shared library payload data for the owner's list and its public mirror.

    ``owner`` owns the bookmarks; ``viewer`` is who is asking (may be
    anonymous). With sort=custom the caller paginates unpaginated (the
    whole set in one page) so drag & drop can reorder it.
    """
    search = query.search
    folder_param = query.folder
    sort = query.sort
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
    folder_qs = folder_qs.annotate(count=folder_count_annotation(allow_adult))
    folders = list(folder_qs)

    # Resolve the viewer's own bookmark status up front so the serializer's
    # `is_bookmarked` never runs a query per row. The private list skips it: every item is bookmarked.
    viewer_bookmarked_ids: set[UUID] = set()
    if not with_progress and getattr(viewer, "is_authenticated", False):
        viewer_bookmarked_ids = set(
            NovelBookmark.objects.filter(user=viewer).values_list("novel_id", flat=True)
        )

    recommendations: QuerySet[Novel] | list[Novel] | None = None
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
            languages=query.languages,
        )

    return LibraryPageData(
        novels=LibraryNovels(bookmarks, viewer, with_progress, viewer_bookmarked_ids),
        sort=sort,
        folders=folders,
        recommendations=recommendations,
        languages=query.languages,
    )


def add_bookmark(user: CustomUser, novel_slug: str) -> tuple[NovelBookmark, bool]:
    """Bookmark ``novel_slug`` (following merge aliases) for ``user``."""
    novel = resolve_novel_slug(novel_slug)
    try:
        bookmark, created = NovelBookmark.objects.get_or_create(user=user, novel=novel)
    except IntegrityError:
        bookmark = NovelBookmark.objects.get(user=user, novel=novel)
        created = False

    if created:
        last_position = (
            NovelBookmark.objects.filter(user=user)
            .exclude(pk=bookmark.pk)
            .aggregate(max_position=Max("position"))["max_position"]
        )
        bookmark.position = (last_position + 1) if last_position is not None else 0
        bookmark.save(update_fields=["position"])
    return bookmark, created


def remove_bookmark(user: CustomUser, novel_slug: str) -> None:
    """Remove ``user``'s bookmark of ``novel_slug`` (aliases followed)."""
    novel = resolve_novel_slug(novel_slug)
    try:
        NovelBookmark.objects.get(user=user, novel=novel).delete()
    except NovelBookmark.DoesNotExist:
        raise NotFound("Bookmark not found") from None


def get_owned_bookmark(user: CustomUser, bookmark_id: UUID) -> NovelBookmark:
    return get_object_or_404(NovelBookmark, id=bookmark_id, user=user)


def _drf_char_value(value: Any, *, trim: bool) -> str | None:
    """DRF ``CharField`` input coercion; raises ``TypeError``/``ValueError`` with its text."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError("Not a valid string.")
    text: str
    if isinstance(value, (int, float)):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        raise TypeError("Not a valid string.")
    if trim:
        text = text.strip()
    if "\x00" in text:
        raise ValueError("Null characters are not allowed.")
    for char in text:
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError(f"Surrogate characters are not allowed: U+{ord(char):X}.")
    return text


def validate_library_item_body(body: dict[str, Any]) -> dict[str, Any]:
    """Replay ``UpdateLibraryItemInputSerializer`` on a dict body.

    Returns only the fields the client sent, validated: ``note`` as
    the string to store (blank becomes None, whitespace kept) and
    ``folder`` as ``UUID | None`` (null/blank/``"null"`` clear it).
    """
    errors: dict[str, list[str]] = {}
    fields: dict[str, Any] = {}
    if "note" in body:
        try:
            note = _drf_char_value(body["note"], trim=False)
        except (TypeError, ValueError) as exc:
            errors["note"] = [str(exc)]
        else:
            fields["note"] = note or None
    if "folder" in body:
        try:
            folder_text = _drf_char_value(body["folder"], trim=True)
        except (TypeError, ValueError) as exc:
            errors["folder"] = [str(exc)]
        else:
            if folder_text in (None, "", "null"):
                fields["folder"] = None
            else:
                try:
                    fields["folder"] = UUID(folder_text)
                except ValueError:
                    errors["folder"] = ["folder must be a folder id or null."]
    if errors:
        raise ValidationError(errors)
    return fields


def update_library_item(
    user: CustomUser, bookmark: NovelBookmark, fields: Mapping[str, Any]
) -> NovelBookmark:
    """Apply validated note/folder fields to one of ``user``'s bookmarks."""
    if "note" in fields:
        bookmark.note = fields["note"]
    if "folder" in fields:
        folder_id = fields["folder"]
        if folder_id is None:
            bookmark.folder = None
        else:
            bookmark.folder = get_object_or_404(LibraryFolder, id=folder_id, user=user)
    bookmark.save()
    return bookmark


def reorder_library(user: CustomUser, entries: Iterable[tuple[UUID, int]]) -> None:
    """Persist a global custom order for ``user``'s bookmarks."""
    by_id = {
        bookmark.id: bookmark for bookmark in NovelBookmark.objects.filter(user=user)
    }
    updated = []
    seen: set[UUID] = set()
    for bookmark_id, position in entries:
        if bookmark_id in seen or bookmark_id not in by_id:
            raise ValidationError("Unknown or duplicate bookmark id in reorder.")
        seen.add(bookmark_id)
        bookmark = by_id[bookmark_id]
        bookmark.position = position
        updated.append(bookmark)

    if updated:
        NovelBookmark.objects.bulk_update(updated, ["position"])


# --- Reader settings -------------------------------------------------------

READER_SETTINGS_SLOTS = {choice for choice, _ in ReaderSettingsSlot.SLOT_CHOICES}

# Settings are a flat set of about fifty values; this leaves plenty of room
READER_SETTINGS_MAX_BYTES = 32 * 1024


class RevisionConflict(ConflictError):
    """A reader-settings save whose base revision is stale; context is the current slot."""

    code = "revision_conflict"


def reader_settings_slot_data(slot: ReaderSettingsSlot) -> dict[str, Any]:
    return {
        "slot": slot.slot,
        "data": slot.data,
        "schema_version": slot.schema_version,
        "revision": slot.revision,
        "updated_at": slot.updated_at,
    }


def check_reader_slot(slot: str) -> None:
    if slot not in READER_SETTINGS_SLOTS:
        raise NotFound("Unknown device type.")


def list_reader_slots(user: CustomUser) -> QuerySet[ReaderSettingsSlot]:
    """The device types ``user`` has saved reader settings for, without the settings."""
    return ReaderSettingsSlot.objects.filter(user=user).order_by("slot")


def _drf_int_value(value: Any) -> int | None:
    """The int DRF's ``IntegerField`` accepts, or None (its "invalid" case)."""
    import re

    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(re.sub(r"\.0*\s*$", "", str(value)))
    except ValueError, TypeError, OverflowError:
        return None


def _reader_data_error(data: Any) -> str | None:
    """The first reason ``data`` cannot be stored in Postgres, or None.

    Walks nested keys/values in document order: strings go through the
    DRF CharField validators (NUL, then surrogates), and non-finite
    floats are rejected -- DRF's JSONField would pass them through
    (``json.dumps`` allows NaN/Infinity) straight into a DataError, so
    their text is our own: "Invalid JSON number.".
    """
    stack: list[Any] = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                _check_char_validators(item)
            except ValueError as exc:
                return str(exc)
        elif isinstance(item, float):
            if not math.isfinite(item):
                return "Invalid JSON number."
        elif isinstance(item, dict):
            for key, value in reversed(list(item.items())):
                stack.append(value)
                stack.append(key)
        elif isinstance(item, (list, tuple)):
            stack.extend(reversed(item))
    return None


def validate_reader_settings_body(body: dict[str, Any]) -> tuple[Any, int, int | None]:
    """Replay ``ReaderSettingsWriteSerializer`` on a dict body.

    Returns ``(data, schema_version, base_revision)``; every field
    error is collected with the serializer's texts.
    """
    errors: dict[str, list[str]] = {}
    data: Any = None
    base_revision: int | None = None

    if "data" not in body:
        errors["data"] = ["This field is required."]
    elif body["data"] is None:
        errors["data"] = ["This field may not be null."]
    elif not isinstance(body["data"], dict):
        errors["data"] = ["Expected an object."]
    elif (data_error := _reader_data_error(body["data"])) is not None:
        errors["data"] = [data_error]
    elif len(json.dumps(body["data"]).encode("utf-8")) > READER_SETTINGS_MAX_BYTES:
        errors["data"] = ["Settings are too large."]
    else:
        data = body["data"]

    parsed_schema_version: int | None = None
    if "schema_version" not in body:
        errors["schema_version"] = ["This field is required."]
    elif body["schema_version"] is None:
        errors["schema_version"] = ["This field may not be null."]
    else:
        parsed_schema_version = _drf_int_value(body["schema_version"])
        if parsed_schema_version is None:
            errors["schema_version"] = ["A valid integer is required."]
        elif parsed_schema_version < 1:
            errors["schema_version"] = [
                "Ensure this value is greater than or equal to 1."
            ]
        elif parsed_schema_version > DRF_INT_MAX:
            errors["schema_version"] = [
                f"Ensure this value is less than or equal to {DRF_INT_MAX}."
            ]

    if "base_revision" not in body:
        errors["base_revision"] = ["This field is required."]
    elif body["base_revision"] is not None:
        parsed_base = _drf_int_value(body["base_revision"])
        if parsed_base is None:
            errors["base_revision"] = ["A valid integer is required."]
        elif parsed_base < 1:
            errors["base_revision"] = [
                "Ensure this value is greater than or equal to 1."
            ]
        else:
            base_revision = parsed_base

    if errors:
        raise ValidationError(errors)
    # errors empty implies schema_version parsed above
    return data, cast(int, parsed_schema_version), base_revision


def get_reader_settings_slot(user: CustomUser, slot: str) -> ReaderSettingsSlot:
    """The saved slot for one device type, or 404 (unknown type or unsaved)."""
    check_reader_slot(slot)
    return get_object_or_404(ReaderSettingsSlot, user=user, slot=slot)


def save_reader_settings(
    user: CustomUser,
    slot: str,
    data: Any,
    schema_version: int,
    base_revision: int | None,
) -> ReaderSettingsSlot:
    """Create or update one device type's settings from ``base_revision``.

    The write must start from the current revision, or from null when
    nothing is saved yet; otherwise :class:`RevisionConflict` carries
    the current copy so a device never overwrites unseen settings.
    """
    try:
        with transaction.atomic():
            saved_slot = (
                ReaderSettingsSlot.objects.select_for_update()
                .filter(user=user, slot=slot)
                .first()
            )
            if saved_slot is None:
                if base_revision is not None:
                    raise RevisionConflict(
                        "Settings changed on the server.",
                        context={"revision": None},
                    )
                saved_slot = ReaderSettingsSlot.objects.create(
                    user=user,
                    slot=slot,
                    data=data,
                    schema_version=schema_version,
                    revision=1,
                )
            elif base_revision != saved_slot.revision:
                raise RevisionConflict(
                    "Settings changed on the server.",
                    context=reader_settings_slot_data(saved_slot),
                )
            else:
                saved_slot.data = data
                saved_slot.schema_version = schema_version
                saved_slot.revision += 1
                saved_slot.save(
                    update_fields=["data", "schema_version", "revision", "updated_at"]
                )
    except IntegrityError:
        # Another first save for this device type landed at the same time
        current = ReaderSettingsSlot.objects.get(user=user, slot=slot)
        raise RevisionConflict(
            "Settings changed on the server.",
            context=reader_settings_slot_data(current),
        ) from None

    return saved_slot
