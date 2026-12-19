"""Novels catalogue (list, detail, rate, autocomplete, home, search).

Ported verbatim from ``views/novels_views``: the queryset construction,
the search ranking/count arithmetic and the home rankings (including
the shared card fetch and the ranking cache) keep the DRF semantics
query for query. The query-string parsers replay the old DRF input
serializers (``SearchNovelsQuerySerializer`` and friends) field by
field -- repeated/comma list values, blank-means-absent choice fields,
the exact validation texts -- collecting errors across fields the way
DRF did, in declared field order. Serializers stay in
``routers/novels``; this module only moves data.
"""

import math
import re
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import (
    Avg,
    Case,
    Count,
    F,
    FloatField,
    Q,
    QuerySet,
    Sum,
    Value,
    When,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce
from django.http import QueryDict

from auth_app.models import CustomUser
from lncrawler_api.api_errors import ValidationError
from lncrawler_api.languages import (
    SHARED_CONSTANTS,
    SUPPORTED_LANGUAGES_SET,
    normalize_language,
)
from lncrawler_api.models import (
    Author,
    AuthorAlias,
    Novel,
    NovelFromSource,
    NovelRating,
    ReadingHistory,
    Tag,
    TagAlias,
    WeeklySourceView,
)
from lncrawler_api.models.reviews_models import Review
from lncrawler_api.utils import resolve_novel_slug
from lncrawler_api.utils.query_helpers import (
    _canonical_tag_names,
    adult_allowed,
    exclude_adult,
    filter_authors,
    filter_genres,
    filter_novel_ids,
    filter_tags,
    novel_queryset,
    sources_queryset,
    text_match_ids,
)
from lncrawler_api.utils.search import title_rank

__all__ = [
    "HOME_RANKING_CACHE_SECONDS",
    "ChaptersBySourceParams",
    "HomeSections",
    "autocomplete_suggestions",
    "home_sections",
    "list_novels_queryset",
    "novel_detail_novel",
    "parse_autocomplete_params",
    "parse_chapters_by_source_params",
    "parse_languages_param",
    "parse_search_params",
    "parse_source_detail_languages",
    "parse_source_epub_volume",
    "rate_novel",
    "search_novels_queryset",
]

_DRF_DECIMAL_RE = re.compile(r"\.0*\s*$")


def _char_error(value: str) -> str | None:
    """DRF CharField's appended validators, in order (null, then surrogates)."""
    if "\x00" in value:
        return "Null characters are not allowed."
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            return f"Surrogate characters are not allowed: U+{ord(char):X}."
    return None


def _repeated_values(
    params: QueryDict, name: str, errors: dict[str, list[str]], *, trim: bool
) -> list[str]:
    """``RepeatedCharField``: every occurrence, child-validated per index."""
    values: list[str] = []
    for index, raw in enumerate(params.getlist(name)):
        value = raw.strip() if trim else raw
        message = _char_error(value)
        if message is not None:
            errors.setdefault(f"{name}.{index}", []).append(message)
            continue
        values.append(value)
    return values


def _languages_values(
    params: QueryDict, name: str, errors: dict[str, list[str]]
) -> list[str]:
    """``LanguagesField``: comma-split, normalized, de-duplicated, supported only.

    The child CharField trims each raw value first (indexed errors); an
    unsupported code is a plain field-level message, as DRF raised it
    from ``to_internal_value`` after the children validated.
    """
    raw_values: list[str] = []
    for index, raw in enumerate(params.getlist(name)):
        value = raw.strip()
        message = _char_error(value)
        if message is not None:
            errors.setdefault(f"{name}.{index}", []).append(message)
            continue
        raw_values.append(value)
    if any(key.startswith(f"{name}.") for key in errors):
        return []
    result: list[str] = []
    for value in raw_values:
        for part in value.split(","):
            code = normalize_language(part)
            if not code:
                continue
            if code not in SUPPORTED_LANGUAGES_SET:
                errors.setdefault(name, []).append(f"Unsupported language: {code}.")
                return result
            if code not in result:
                result.append(code)
    return result


def _choice_value(
    params: QueryDict,
    name: str,
    choices: Iterable[str],
    errors: dict[str, list[str]],
    *,
    required: bool = False,
    allow_blank: bool = False,
) -> str | None:
    """DRF ``ChoiceField`` over a query string (last repeated value wins).

    Absent -- or blank when not required -- reads as "no value" (None),
    which is how DRF's required=False fields fell through to their
    defaults in the old object-level ``validate``. Blank with
    ``allow_blank`` returns "". Anything else invalid names the raw
    value, untrimmed, exactly as DRF formatted it.
    """
    raw = params.get(name)
    if raw is None:
        if required:
            errors.setdefault(name, []).append("This field is required.")
        return None
    if raw == "":
        if allow_blank:
            return ""
        if not required:
            return None
    if raw not in choices:
        errors.setdefault(name, []).append(f'"{raw}" is not a valid choice.')
        return None
    return raw


def parse_languages_param(params: QueryDict) -> list[str]:
    """The ``languages`` parameter of the detail/home query serializers."""
    errors: dict[str, list[str]] = {}
    languages = _languages_values(params, "languages", errors)
    if errors:
        raise ValidationError(errors)
    return languages


# DRF IntegerField.MAX_STRING_LENGTH: longer text is refused before it is parsed.
_MAX_INTEGER_TEXT = 1000
# The largest value a signed 64-bit id can hold (the ``around`` chapter number's ceiling).
_BIGINT_MAX = 2**63 - 1


def _integer_value(
    params: QueryDict,
    name: str,
    errors: dict[str, list[str]],
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    """DRF ``IntegerField`` over a query string (last repeated value wins).

    Absent or blank reads as "no value" (``required=False``). The text is parsed
    the way DRF did: one trailing ``.0`` is dropped (``"3.0"`` is 3), anything
    else that is not an integer is refused, and so is text over
    ``MAX_STRING_LENGTH`` characters.
    """
    raw = params.get(name)
    if raw is None or raw == "":
        return None
    if len(raw) > _MAX_INTEGER_TEXT:
        errors.setdefault(name, []).append("String value too large.")
        return None
    try:
        value = int(_DRF_DECIMAL_RE.sub("", raw))
    except ValueError:
        errors.setdefault(name, []).append("A valid integer is required.")
        return None
    if minimum is not None and value < minimum:
        errors.setdefault(name, []).append(
            f"Ensure this value is greater than or equal to {minimum}."
        )
        return None
    if maximum is not None and value > maximum:
        errors.setdefault(name, []).append(
            f"Ensure this value is less than or equal to {maximum}."
        )
        return None
    return value


@dataclass(frozen=True)
class ChaptersBySourceParams:
    search: str
    around: int | None


def parse_source_detail_languages(params: QueryDict) -> list[str]:
    """The ``languages`` parameter of the source page (``SourceDetailQuerySerializer``)."""
    errors: dict[str, list[str]] = {}
    languages = _languages_values(params, "languages", errors)
    if errors:
        raise ValidationError(errors)
    return languages


def parse_chapters_by_source_params(params: QueryDict) -> ChaptersBySourceParams:
    """Replay ``NovelChaptersBySourceQuerySerializer`` (``search``, ``around``).

    ``search`` is a DRF CharField with ``default=""``: trimmed, blank reads as
    "". Its NUL/surrogate validators run on the trimmed text. A query string
    cannot carry a surrogate (Django decodes it with ``errors="replace"``), so the
    first message ``_char_error`` gives is the only one DRF could raise here.
    """
    errors: dict[str, list[str]] = {}
    search = ""
    raw_search = params.get("search")
    if raw_search is not None and raw_search.strip():
        search = raw_search.strip()
        message = _char_error(search)
        if message is not None:
            errors.setdefault("search", []).append(message)
            search = ""
    around = _integer_value(params, "around", errors, minimum=1, maximum=_BIGINT_MAX)
    if errors:
        raise ValidationError(errors)
    return ChaptersBySourceParams(search=search, around=around)


def parse_source_epub_volume(params: QueryDict) -> int | None:
    """The ``volume`` parameter of the EPUB download (``SourceEpubQuerySerializer``)."""
    errors: dict[str, list[str]] = {}
    volume = _integer_value(params, "volume", errors)
    if errors:
        raise ValidationError(errors)
    return volume


@dataclass(frozen=True)
class SearchParams:
    query: str
    tags: list[str]
    exclude_tags: list[str]
    authors: list[str]
    genres: list[str]
    status: str
    languages: list[str]
    min_rating: float | None
    sort_by: str
    sort_order: str
    adult: str


def parse_search_params(params: QueryDict, viewer: CustomUser | None) -> SearchParams:
    """Replay ``SearchNovelsQuerySerializer`` (fields in declared order).

    Errors collect across fields and raise once, as DRF's serializer
    did; the object-level defaults (merged languages, sort order,
    adult visibility) only apply to a clean parse, again as DRF did.
    """
    errors: dict[str, list[str]] = {}

    raw_query = params.get("query") or ""
    query = raw_query.strip()
    message = _char_error(query)
    if message is not None:
        errors.setdefault("query", []).append(message)

    tags = _repeated_values(params, "tag", errors, trim=False)
    exclude_tags = _repeated_values(params, "exclude_tag", errors, trim=False)
    authors = _repeated_values(params, "author", errors, trim=False)
    genres = _repeated_values(params, "genre", errors, trim=False)

    status = (
        _choice_value(
            params,
            "status",
            [value for value, _label in NovelFromSource.STATUS_CHOICES],
            errors,
            allow_blank=True,
        )
        or ""
    )

    languages = _languages_values(params, "languages", errors)
    for code in _languages_values(params, "language", errors):
        if code not in languages:
            languages.append(code)

    min_rating: float | None = None
    raw_min = params.get("min_rating")
    if raw_min:  # blank reads as absent (required=False)
        try:
            parsed = float(raw_min)
        except TypeError, ValueError:
            parsed = None
        if parsed is None or not math.isfinite(parsed):
            errors.setdefault("min_rating", []).append("A valid number is required.")
        elif parsed > 5:
            errors.setdefault("min_rating", []).append(
                "Ensure this value is less than or equal to 5."
            )
        elif parsed < 0:
            errors.setdefault("min_rating", []).append(
                "Ensure this value is greater than or equal to 0."
            )
        else:
            min_rating = parsed

    sort_by = (
        _choice_value(params, "sort_by", SHARED_CONSTANTS["novel_sorts"], errors)
        or "popularity"
    )
    sort_order = _choice_value(params, "sort_order", ["asc", "desc"], errors)
    if sort_order is None:
        sort_order = "desc" if sort_by == "popularity" else "asc"
    adult = _choice_value(params, "adult", ["hide", "show", "only"], errors)
    if adult is None:
        adult = "show" if adult_allowed(viewer) else "hide"

    if errors:
        raise ValidationError(errors)
    return SearchParams(
        query=query,
        tags=tags,
        exclude_tags=exclude_tags,
        authors=authors,
        genres=genres,
        status=status,
        languages=languages,
        min_rating=min_rating,
        sort_by=sort_by,
        sort_order=sort_order,
        adult=adult,
    )


@dataclass(frozen=True)
class AutocompleteParams:
    search_type: str
    query: str
    limit: int


def parse_autocomplete_params(params: QueryDict) -> AutocompleteParams:
    """Replay ``AutocompleteSuggestionQuerySerializer`` (type, query, limit)."""
    errors: dict[str, list[str]] = {}
    search_type = _choice_value(
        params, "type", ["tag", "genre", "author"], errors, required=True
    )
    query = (params.get("query") or "").strip()
    message = _char_error(query)
    if message is not None:
        errors.setdefault("query", []).append(message)
    limit = 10
    raw_limit = params.get("limit")
    if raw_limit is not None and raw_limit != "":
        try:
            parsed_limit = int(_DRF_DECIMAL_RE.sub("", str(raw_limit)))
        except TypeError, ValueError, OverflowError:
            errors.setdefault("limit", []).append("A valid integer is required.")
        else:
            if parsed_limit < 1:
                errors.setdefault("limit", []).append(
                    "Ensure this value is greater than or equal to 1."
                )
            elif parsed_limit > 50:
                errors.setdefault("limit", []).append(
                    "Ensure this value is less than or equal to 50."
                )
            else:
                limit = parsed_limit
    elif raw_limit == "":
        # DRF IntegerField with required=False: blank reads as absent.
        pass
    if errors:
        raise ValidationError(errors)
    return AutocompleteParams(search_type=search_type or "", query=query, limit=limit)


def list_novels_queryset(
    viewer: CustomUser | None,
) -> tuple[QuerySet[Novel], int]:
    """List endpoint: adult-filtered novels by slug, with the bare-id total."""
    novels = exclude_adult(Novel.objects.all(), viewer)
    # Count a bare id queryset so the paginator doesn't recompute the card
    # subqueries for every row just to get a total.
    total_count = novels.order_by().values("pk").count()
    novels = novel_queryset(novels, viewer).order_by("slug")
    return novels, total_count


def novel_detail_novel(
    novel_slug: str,
    viewer: CustomUser | None,
    client_ip: str | None,
) -> Novel:
    """Resolve the slug (merge aliases included) and load the detail profile."""
    novel = resolve_novel_slug(novel_slug)
    return novel_queryset(
        Novel.objects.filter(pk=novel.pk),
        viewer,
        profile="detail",
        ip=client_ip,
    ).get()


def rate_novel(
    novel_slug: str,
    viewer: CustomUser | None,
    client_ip: str | None,
    rating_value: int,
) -> dict[str, Any]:
    """Rate a novel 1-5, keyed by user or (anonymous) IP; return the summary."""
    novel = resolve_novel_slug(novel_slug)

    # Logged-in users are keyed by user; anonymous visitors fall back to IP
    # (same pattern as comments/reactions).
    if viewer is not None:
        lookup: dict[str, Any] = {"novel": novel, "user": viewer}
    else:
        if not client_ip:
            raise ValidationError("Could not determine your IP address.")
        lookup = {"novel": novel, "user": None, "ip_address": client_ip}

    # A concurrent first-time rating for the same (novel, user/ip) can win the
    # insert race between our get and create; catch the unique-constraint
    # violation and fall back to updating the row the other request inserted.
    try:
        with transaction.atomic():
            NovelRating.objects.update_or_create(
                defaults={"rating": rating_value},
                **lookup,  # ty: ignore[invalid-argument-type] -- ty infers the lookup dict value union more strictly than django-stubs (mypy accepts)
            )
    except IntegrityError:
        NovelRating.objects.filter(**lookup).update(rating=rating_value)

    # Get updated average rating
    avg_rating = novel.ratings.aggregate(avg_rating=Avg("rating"))["avg_rating"]  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    rating_count = novel.ratings.count()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin

    return {
        "avg_rating": round(avg_rating, 1) if avg_rating else None,
        "rating_count": rating_count,
        "user_rating": rating_value,
    }


def search_novels_queryset(
    params: SearchParams, viewer: CustomUser | None
) -> tuple[QuerySet[Novel], int, int]:
    """The search queryset plus its total and hidden-adult count.

    Verbatim DRF port: text ranking, tag/author/genre/status/language
    filters, projection sorts, and the hide-branch aggregate that
    counts the adult matches it drops.
    """
    tags = _canonical_tag_names(params.tags)
    exclude_tags = _canonical_tag_names(params.exclude_tags)
    authors = params.authors
    # Any tag name resolves here (aliases via Tag.find); `is_genre` is not re-checked
    # (the autocomplete with type=genre only offers is_genre tags). Several values
    # intersect, and a blank value matches nothing, as a blank `tag` does.
    genres = params.genres
    status = params.status
    # The parser merges the multi-value "languages" parameter with the
    # legacy single "language" one.
    languages = params.languages
    min_rating_val = params.min_rating
    sort_by = params.sort_by
    sort_order = params.sort_order
    # Adult filter: hide (default), show (mixed in), only (adult only). The
    # parser defaults it from the viewer's account setting.
    adult = params.adult

    # Start with all novels
    novels_query = Novel.objects.all()

    # "hide" is applied after the other filters, once the hidden count is known.
    if adult == "only":
        novels_query = novels_query.filter(is_adult=True)

    # Apply search query if provided
    if params.query:
        # Authors are intentionally not searched here (use ?author= or the author
        # autocomplete instead). The matching ids come from one query, run once.
        nq, title_ids, matching_ids = text_match_ids(params.query)
        novels_query = filter_novel_ids(novels_query, matching_ids).annotate(
            # Lower is better: tier (exact, prefix, substring, typo, synopsis-only) * 10 minus the
            # title closeness rounded to 0.1, so the chosen sort still breaks near-ties.
            # Title rank is only computed for title hits (its correlated subqueries are slow);
            # synopsis-only novels get 40, the same "no title match" value title_rank uses.
            _rank=Case(
                When(
                    id__in=RawSQL("SELECT unnest(%s::uuid[])", [title_ids]),
                    then=title_rank(nq),
                ),
                default=Value(40.0),
                output_field=FloatField(),
            ),
        )

    # Filter by tags, excluded tags, authors and genres
    novels_query = filter_tags(novels_query, tags, exclude_tags)
    novels_query = filter_authors(novels_query, authors)
    novels_query = filter_genres(novels_query, genres)

    # Filter by status
    if status:
        novels_query = novels_query.filter(sources__status=status).distinct()

    # Filter by language(s)
    if languages:
        novels_query = novels_query.filter(sources__language__in=languages).distinct()

    # Filter by minimum rating (decimals allowed: "4.5").
    if min_rating_val is not None:
        # Average rating >= min_rating, read from the scheduler-refreshed
        # projection. Unrated novels project to 0 and every real average is
        # >= 1, so the floor of 1 keeps them excluded as before.
        novels_query = novels_query.filter(rank_avg_rating__gte=max(min_rating_val, 1))

    # Apply sorting
    # The popularity, trending, rating and last_updated sorts read scheduler-refreshed projections
    # (up to ~5 min stale).
    if sort_by == "rating":
        order_field = "-rank_avg_rating" if sort_order == "desc" else "rank_avg_rating"
        novels_query = novels_query.order_by(order_field, "slug")
    elif sort_by == "title":
        # The slug is the slugified canonical title: same order, and indexed.
        order_field = "-slug" if sort_order == "desc" else "slug"
        novels_query = novels_query.order_by(order_field)
    elif sort_by == "date_added":
        order_field = "-created_at" if sort_order == "desc" else "created_at"
        novels_query = novels_query.order_by(order_field)
    elif sort_by == "popularity":
        # Total view count for popularity, from the rank_total_views projection
        order_field = (
            "-rank_total_views" if sort_order == "desc" else "rank_total_views"
        )
        novels_query = novels_query.order_by(order_field, "slug")
    elif sort_by == "trending":
        # Rolling 7-day view count for trending, from the rank_week_views projection
        order_field = "-rank_week_views" if sort_order == "desc" else "rank_week_views"
        novels_query = novels_query.order_by(order_field, "slug")
    elif sort_by == "last_updated":
        # The novel's most recent chapter update over its sources, from the
        # rank_last_update projection (no join, so the count skips sources).
        # Never-updated novels (NULL) sort last in both directions.
        # Up to one rankings refresh stale, and not scoped to the language filter.
        if sort_order == "desc":
            last_update = F("rank_last_update").desc(nulls_last=True)
        else:
            last_update = F("rank_last_update").asc(nulls_last=True)
        novels_query = novels_query.order_by(last_update, "slug")
    else:
        # Default sorting by title
        novels_query = novels_query.order_by("slug")

    # With a text query, exact/near title matches outrank the chosen sort; the
    # chosen sort still breaks ties between equally close matches.
    if params.query:
        order = ["_rank", *novels_query.query.order_by]
        # pk last, so equal-rank pages stay stable between requests
        if order[-1] not in ("pk", "id"):
            order.append("pk")
        novels_query = novels_query.order_by(*order)

    # The _rank annotation is display-only, so the count skips it; the full
    # SELECT would evaluate it for every match just to page 20 rows.
    count_values = novels_query.order_by().values("pk")
    count_queryset = count_values

    # Hidden adult matches: the ones the filters found that "hide" drops. Both
    # figures come from one aggregate over the same filtered set (before the hide
    # filter), so the UI can say how many results were left out. The pk__in wrap
    # is needed because the values('pk') set can't carry is_adult.
    count = None
    hidden_adult = 0
    if adult == "hide":
        totals = Novel.objects.filter(pk__in=count_values).aggregate(
            visible=Count("pk", filter=Q(is_adult=False)),
            hidden=Count("pk", filter=Q(is_adult=True)),
        )
        count = totals["visible"]
        hidden_adult = totals["hidden"]
        novels_query = novels_query.filter(is_adult=False)

    # Resolve everything the serializer needs up front, then paginate.
    novels_query = novel_queryset(novels_query, viewer, languages=languages)

    # ``count`` is precomputed only by the hide branch above; otherwise the
    # bare-id count set carries the total.
    total_count = count if count is not None else count_queryset.count()
    return novels_query, total_count, hidden_adult


class _HasPk(Protocol):
    pk: Any


class _AliasRow(Protocol):
    name: str


class _NamedCountRow(Protocol):
    name: str
    novel_count: int


def _name_suggestions[RowT: _NamedCountRow, AliasT: _AliasRow](
    names: Iterable[RowT],
    aliases: Iterable[AliasT],
    canonical_of: Callable[[AliasT], RowT],
    key: Callable[[RowT], Hashable],
    limit: int,
) -> list[dict[str, Any]]:
    """Autocomplete entries for the canonical ``names`` matching a query, merged with the canonical
    entries of the matching ``aliases`` (display-only: the canonical name stays the selected value and
    the alias that matched is reported as ``alias``). ``canonical_of`` maps an alias to its canonical
    row and ``key`` identifies a canonical row in the merge. Sorted by novel count, then name."""
    suggestions: dict[Hashable, dict[str, Any]] = {
        key(row): {"name": row.name, "count": row.novel_count}
        for row in list(names)[:limit]
    }
    for alias in list(aliases)[:limit]:
        canonical = canonical_of(alias)
        entry = suggestions.get(key(canonical))
        if entry is None:
            suggestions[key(canonical)] = {
                "name": canonical.name,
                "count": canonical.novel_count,
                "alias": alias.name,
            }
        else:
            entry.setdefault("alias", alias.name)
    return sorted(suggestions.values(), key=lambda s: (-s["count"], s["name"]))[:limit]


def autocomplete_suggestions(
    search_type: str, query: str, limit: int
) -> list[dict[str, Any]]:
    """Tag/genre/author suggestions for the autocomplete box."""
    if len(query) < 1:
        return []

    if search_type in ("tag", "genre"):
        # `genre` is the tag branch restricted to the tags the vote flagged (`is_genre`).
        # Merged-away names surface their canonical tag, so old searches still find it.
        tag_filter = {"is_genre": True} if search_type == "genre" else {}
        alias_filter = {"tag__is_genre": True} if search_type == "genre" else {}
        return _name_suggestions(
            Tag.objects.filter(name__icontains=query, **tag_filter).order_by(
                "-novel_count", "name"
            ),
            TagAlias.objects.filter(name__icontains=query, **alias_filter)
            .select_related("tag")
            .order_by("-tag__novel_count", "tag__name", "name"),
            canonical_of=lambda alias: alias.tag,
            key=lambda tag: tag.name,
            limit=limit,
        )

    # Merged-away author names surface their author, so old searches still find it.
    return _name_suggestions(
        Author.objects.filter(name__icontains=query).order_by("-novel_count", "name"),
        AuthorAlias.objects.filter(name__icontains=query, author__is_blocked=False)
        .select_related("author")
        .order_by("-author__novel_count", "author__name", "name"),
        canonical_of=lambda alias: alias.author,
        key=lambda author: author.pk,
        limit=limit,
    )


# How long the home page's ranking id lists are reused before being recomputed
HOME_RANKING_CACHE_SECONDS = 120


def _in_order[ObjT: _HasPk](queryset: Iterable[ObjT], ids: Iterable[Any]) -> list[ObjT]:
    """Return the objects of ``queryset`` (a queryset or a list) in the order of ``ids``."""
    by_pk = {obj.pk: obj for obj in queryset}
    return [by_pk[pk] for pk in ids if pk in by_pk]


@dataclass(frozen=True)
class HomeSections:
    top_novels: list[Novel]
    trending_novels: list[Novel]
    top_rated_novels: list[Novel]
    recently_added: list[Novel]
    recently_updated: list[NovelFromSource]
    recent_reviews: list[Review]
    recommended_novels: list[Novel] | QuerySet[Novel]


def home_sections(viewer: CustomUser | None, languages: list[str]) -> HomeSections:
    """Every home section's rows, in section order (the DRF home page).

    When ``languages`` is non-empty every section is restricted to novels
    available in those content languages; the rankings merge the selected
    languages together.
    """
    # Base queryset, optionally restricted to novels with a source in the
    # selected languages.
    # Only the filters: the rankings read ids, and the cards are built in the card fetch below.
    base_queryset = exclude_adult(Novel.objects.filter(is_dmca=False), viewer)
    if languages:
        # Match novels having a source in the selected languages without
        # joining sources: a join forces DISTINCT, so every ranking subquery
        # runs over the deduplicated set before LIMIT instead of a top-N scan.
        base_queryset = base_queryset.filter(
            pk__in=NovelFromSource.objects.filter(language__in=languages).values(
                "novel"
            )
        )

    # Rankings sum the already-stored per-source projections (total_views is
    # maintained by WeeklySourceView.increment_for_source) in a single
    # aggregate join, scoped to the selected languages. The base queryset
    # filters languages via pk__in (no source join), so this join adds no
    # duplicate rows and each novel's sources are summed in one pass instead
    # of one correlated subquery per novel.
    language_filter = Q(sources__language__in=languages) if languages else Q()
    week_filter = Q(
        sources__weekly_views__granularity=WeeklySourceView.DAY,
        sources__weekly_views__day__gte=WeeklySourceView.window_start(),
    )

    # Top novels (most popular), ranked by all-time views.
    top_novels = base_queryset.annotate(
        total_views=Coalesce(
            Sum("sources__total_views", filter=language_filter), Value(0)
        )
    ).order_by("-total_views", "slug")[:12]

    # Trending novels (rolling 7-day views).
    trending_novels = base_queryset.annotate(
        week_views=Coalesce(
            Sum(
                "sources__weekly_views__views",
                filter=language_filter & week_filter,
            ),
            Value(0),
        )
    ).order_by("-week_views", "slug")[:12]

    # Top rated novels
    top_rated_novels = base_queryset.annotate(
        avg_rating=Coalesce(Avg("ratings__rating"), Value(0.0))
    ).order_by("-avg_rating", "slug")[:12]

    # Recently added novels, one entry per novel (by creation time). Distinct
    # from recently_updated below, which lists per-source chapter updates.
    recently_added = base_queryset.order_by("-created_at")[:12]

    # for the recently updated it's a list of NovelFromSource insead of Novel that we want
    # NULLs sort first on PostgreSQL by default; never-updated sources would top
    # the strip, so push them to the end.
    recently_updated_qs = sources_queryset().filter(novel__is_dmca=False)
    # Novel-level: hide the whole novel if more than half of its sources are adult.
    recently_updated_qs = exclude_adult(recently_updated_qs, viewer, "novel__")
    recently_updated_qs = recently_updated_qs.order_by(
        F("last_chapter_update").desc(nulls_last=True)
    )
    if languages:
        recently_updated_qs = recently_updated_qs.filter(language__in=languages)
    recently_updated = recently_updated_qs[:12]

    # The ranking id lists are the expensive part and are shared by every viewer
    # with the same language set and adult setting, so only those are cached.
    rank_key = (
        f"home:rank:v1:{','.join(sorted(languages))}:{int(adult_allowed(viewer))}"
    )
    rankings = cache.get(rank_key)
    if rankings is None:
        rankings = {
            "top_novels": list(
                top_novels.prefetch_related(None).values_list("pk", flat=True)
            ),
            "trending_novels": list(
                trending_novels.prefetch_related(None).values_list("pk", flat=True)
            ),
            "top_rated_novels": list(
                top_rated_novels.prefetch_related(None).values_list("pk", flat=True)
            ),
            "recently_added": list(
                recently_added.prefetch_related(None).values_list("pk", flat=True)
            ),
            "recently_updated": list(
                recently_updated.prefetch_related(None).values_list("pk", flat=True)
            ),
        }
        cache.set(rank_key, rankings, HOME_RANKING_CACHE_SECONDS)

    # The four novel sections share one card fetch: their rankings overlap, so a single query (and its
    # source, author and tag prefetches) serves them all. Each section is still rebuilt in its own cached
    # order. DMCA and adult filters are re-applied so a takedown or a newly adult novel drops off
    # immediately instead of lingering for the cache TTL.
    card_ids = {
        pk
        for ids in (
            rankings["top_novels"],
            rankings["trending_novels"],
            rankings["top_rated_novels"],
            rankings["recently_added"],
        )
        for pk in ids
    }
    cards = list(
        novel_queryset(
            exclude_adult(Novel.objects.filter(pk__in=card_ids, is_dmca=False), viewer),
            viewer,
            languages=languages,
        )
    )
    top_novel_cards = _in_order(cards, rankings["top_novels"])
    trending_novel_cards = _in_order(cards, rankings["trending_novels"])
    top_rated_novel_cards = _in_order(cards, rankings["top_rated_novels"])
    recently_added_cards = _in_order(cards, rankings["recently_added"])
    recently_updated_fresh = sources_queryset().filter(
        pk__in=rankings["recently_updated"], novel__is_dmca=False
    )
    recently_updated_fresh = exclude_adult(recently_updated_fresh, viewer, "novel__")
    recently_updated_cards = _in_order(
        recently_updated_fresh, rankings["recently_updated"]
    )

    # Get recent reviews (restricted to novels in the selected languages)
    recent_reviews_qs = Review.objects.select_related(
        "user", "novel__canonical_source"
    ).filter(novel__is_dmca=False)
    recent_reviews_qs = exclude_adult(recent_reviews_qs, viewer, "novel__")
    recent_reviews_qs = recent_reviews_qs.order_by("-created_at")
    if languages:
        recent_reviews_qs = recent_reviews_qs.filter(
            novel__in=NovelFromSource.objects.filter(language__in=languages).values(
                "novel"
            )
        )
    recent_reviews = list(recent_reviews_qs[:4])

    # "Recommended for you" (authenticated users with reading history only):
    # seed from the last five novels read, aggregate their similarities, and
    # exclude every novel the user already read. Anonymous visitors skip this
    # entirely, so the public home path is untouched.
    recommended_novels: list[Any] | QuerySet[Novel] = []
    if viewer is not None:
        from lncrawler_api.services.library import get_novel_recommendations

        # One ordered fetch serves both the similarity seeds (last five) and
        # the exclusion set (every novel already read).
        read_ids = list(
            ReadingHistory.objects.filter(user=viewer)
            .order_by("-last_read_at")
            .values_list("novel_id", flat=True)
        )
        if read_ids:
            recommended_novels = get_novel_recommendations(
                viewer,
                read_ids[:5],
                viewer=viewer,
                exclude_ids=read_ids,
                languages=languages,
            )

    return HomeSections(
        top_novels=top_novel_cards,
        trending_novels=trending_novel_cards,
        top_rated_novels=top_rated_novel_cards,
        recently_added=recently_added_cards,
        recently_updated=recently_updated_cards,
        recent_reviews=recent_reviews,
        recommended_novels=recommended_novels,
    )
