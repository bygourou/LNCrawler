from collections.abc import Callable, Hashable, Iterable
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
from drf_spectacular.utils import extend_schema_field
from rest_framework.decorators import api_view
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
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
from lncrawler_api.pagination import PAGE_PARAMETERS, page_serializer, paginate
from lncrawler_api.serializers import NovelSerializer
from lncrawler_api.serializers.novels_serializers import (
    AutocompleteSuggestionQuerySerializer,
    AutocompleteSuggestionSerializer,
    HomePageQuerySerializer,
    HomePageSerializer,
    NovelDetailQuerySerializer,
    RateNovelInputSerializer,
    RatingSummarySerializer,
    SearchNovelsExtrasSerializer,
    SearchNovelsQuerySerializer,
)
from lncrawler_api.serializers.reading_lists_serializers import (
    ReadingListSerializer,
)
from lncrawler_api.serializers.reviews_serializers import ReviewSerializer
from lncrawler_api.utils import get_client_ip, resolve_novel_slug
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


@extend_schema(
    operation_id="list_novels",
    parameters=PAGE_PARAMETERS,
    responses={200: page_serializer(NovelSerializer)},
)
@api_view(["GET"])
def list_novels(request: Request) -> Response:
    """
    List all novels with pagination
    """
    novels = exclude_adult(Novel.objects.all(), request.user)
    # Count a bare id queryset so the paginator doesn't recompute the card
    # subqueries for every row just to get a total.
    total_count = novels.order_by().values("pk").count()
    novels = novel_queryset(novels, request.user).order_by("slug")
    return paginate(
        request,
        novels,
        NovelSerializer,
        page_size=20,
        max_page_size=50,
        count=total_count,
    )


@extend_schema(
    operation_id="get_novel_detail",
    parameters=[NovelDetailQuerySerializer],
    responses={200: NovelSerializer(profile="detail")},
)
@api_view(["GET"])
def novel_detail_by_slug(request: Request, novel_slug: str) -> Response:
    """
    Get details for a specific novel using its slug
    """
    detail_serializer = NovelDetailQuerySerializer(data=request.query_params)
    detail_serializer.is_valid(raise_exception=True)
    languages: list[str] = detail_serializer.validated_data["languages"]
    novel = resolve_novel_slug(novel_slug)
    novel = novel_queryset(
        Novel.objects.filter(pk=novel.pk),
        request.user,
        profile="detail",
        ip=get_client_ip(request),
    ).get()
    serializer = NovelSerializer(
        novel,
        context={
            "request": request,
            "languages": languages,
        },
        profile="detail",
    )
    return Response(serializer.data)


@extend_schema(
    request=RateNovelInputSerializer, responses={200: RatingSummarySerializer}
)
@api_view(["POST"])
def rate_novel(request: Request, novel_slug: str) -> Response:
    """
    Rate a novel from 1-5 stars
    """
    rating_serializer = RateNovelInputSerializer(data=request.data)
    rating_serializer.is_valid(raise_exception=True)
    rating_value: int = rating_serializer.validated_data["rating"]

    novel = resolve_novel_slug(novel_slug)

    # Logged-in users are keyed by user; anonymous visitors fall back to IP
    # (same pattern as comments/reactions).
    if request.user.is_authenticated:
        lookup: dict[str, Any] = {"novel": novel, "user": request.user}
    else:
        client_ip = get_client_ip(request)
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

    return Response(
        RatingSummarySerializer(
            {
                "avg_rating": round(avg_rating, 1) if avg_rating else None,
                "rating_count": rating_count,
                "user_rating": rating_value,
            }
        ).data
    )


@extend_schema(
    parameters=[SearchNovelsQuerySerializer, *PAGE_PARAMETERS],
    responses={
        200: page_serializer(NovelSerializer, extra=SearchNovelsExtrasSerializer)
    },
)
@api_view(["GET"])
def search_novels(request: Request) -> Response:
    """
    Search novels with various filters
    """
    search_serializer = SearchNovelsQuerySerializer(
        data=request.query_params, context={"request": request}
    )
    search_serializer.is_valid(raise_exception=True)
    params: dict[str, Any] = search_serializer.validated_data
    query: str = params["query"]
    tags = _canonical_tag_names(params["tag"])
    exclude_tags = _canonical_tag_names(params["exclude_tag"])
    authors: list[str] = params["author"]
    # Any tag name resolves here (aliases via Tag.find); `is_genre` is not re-checked
    # (the autocomplete with type=genre only offers is_genre tags). Several values
    # intersect, and a blank value matches nothing, as a blank `tag` does.
    genres: list[str] = params["genre"]
    status: str = params["status"]
    # The serializer merges the multi-value "languages" parameter with the
    # legacy single "language" one.
    languages: list[str] = params["languages"]
    min_rating_val: float | None = params.get("min_rating")
    sort_by: str = params["sort_by"]
    sort_order: str = params["sort_order"]
    # Adult filter: hide (default), show (mixed in), only (adult only). The
    # serializer defaults it from the viewer's account setting.
    adult: str = params["adult"]

    # Start with all novels
    novels_query = Novel.objects.all()

    # "hide" is applied after the other filters, once the hidden count is known.
    if adult == "only":
        novels_query = novels_query.filter(is_adult=True)

    # Apply search query if provided
    if query:
        # Authors are intentionally not searched here (use ?author= or the author
        # autocomplete instead). The matching ids come from one query, run once.
        nq, title_ids, matching_ids = text_match_ids(query)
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
    if query:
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
    novels_query = novel_queryset(novels_query, request.user, languages=languages)

    # ``count`` is precomputed only by the hide branch above; otherwise the
    # bare-id count set carries the total.
    total_count = count if count is not None else count_queryset.count()

    return paginate(
        request,
        novels_query,
        NovelSerializer,
        page_size=20,
        max_page_size=50,
        context={"languages": languages},
        count=total_count,
        extra=SearchNovelsExtrasSerializer(
            {
                "hidden_adult": hidden_adult,
                "filters": {
                    "statuses": [
                        "Ongoing",
                        "Completed",
                        "Unknown",
                        "On Hiatus",
                        "Cancelled",
                    ],
                },
            }
        ),
    )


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


@extend_schema(
    parameters=[AutocompleteSuggestionQuerySerializer],
    responses={200: AutocompleteSuggestionSerializer(many=True)},
)
@api_view(["GET"])
def autocomplete_suggestion(request: Request) -> Response:
    """
    Get autocomplete suggestions for tags, or authors with novel counts
    """
    autocomplete_serializer = AutocompleteSuggestionQuerySerializer(
        data=request.query_params
    )
    autocomplete_serializer.is_valid(raise_exception=True)
    autocomplete_params: dict[str, Any] = autocomplete_serializer.validated_data
    search_type: str = autocomplete_params["type"]
    query: str = autocomplete_params["query"]
    limit: int = autocomplete_params["limit"]

    if len(query) < 1:
        return Response(AutocompleteSuggestionSerializer([], many=True).data)

    if search_type in ("tag", "genre"):
        # `genre` is the tag branch restricted to the tags the vote flagged (`is_genre`).
        # Merged-away names surface their canonical tag, so old searches still find it.
        tag_filter = {"is_genre": True} if search_type == "genre" else {}
        alias_filter = {"tag__is_genre": True} if search_type == "genre" else {}
        suggestions = _name_suggestions(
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

    elif search_type == "author":
        # Merged-away names surface their author, so old searches still find it.
        suggestions = _name_suggestions(
            Author.objects.filter(name__icontains=query).order_by(
                "-novel_count", "name"
            ),
            AuthorAlias.objects.filter(name__icontains=query, author__is_blocked=False)
            .select_related("author")
            .order_by("-author__novel_count", "author__name", "name"),
            canonical_of=lambda alias: alias.author,
            key=lambda author: author.pk,
            limit=limit,
        )

    else:
        raise ValidationError("Invalid search type")

    return Response(AutocompleteSuggestionSerializer(suggestions, many=True).data)


# How long the home page's ranking id lists are reused before being recomputed
HOME_RANKING_CACHE_SECONDS = 120


def _in_order[ObjT: _HasPk](queryset: Iterable[ObjT], ids: Iterable[Any]) -> list[ObjT]:
    """Return the objects of ``queryset`` (a queryset or a list) in the order of ``ids``."""
    by_pk = {obj.pk: obj for obj in queryset}
    return [by_pk[pk] for pk in ids if pk in by_pk]


@extend_schema(
    parameters=[HomePageQuerySerializer], responses={200: HomePageSerializer}
)
@api_view(["GET"])
def home_page(request: Request) -> Response:
    """
    Get all data needed for the home page in a single request.

    When the ``languages`` query parameter is present (and non-empty) every
    section is restricted to novels available in those content languages; the
    rankings merge the selected languages together. The frontend omits the
    parameter when the user disabled language segregation.
    """
    home_serializer = HomePageQuerySerializer(data=request.query_params)
    home_serializer.is_valid(raise_exception=True)
    # Selected content languages (empty list = no segregation)
    languages: list[str] = home_serializer.validated_data["languages"]
    serializer_context = {"request": request, "languages": languages}

    # Base queryset, optionally restricted to novels with a source in the
    # selected languages.
    # Only the filters: the rankings read ids, and the cards are built in the card fetch below.
    base_queryset = exclude_adult(Novel.objects.filter(is_dmca=False), request.user)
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
    recently_updated_qs = exclude_adult(recently_updated_qs, request.user, "novel__")
    recently_updated_qs = recently_updated_qs.order_by(
        F("last_chapter_update").desc(nulls_last=True)
    )
    if languages:
        recently_updated_qs = recently_updated_qs.filter(language__in=languages)
    recently_updated = recently_updated_qs[:12]

    # The ranking id lists are the expensive part and are shared by every viewer
    # with the same language set and adult setting, so only those are cached.
    # The cards are re-fetched per request so per-viewer fields (bookmarks,
    # reading history) stay current.
    rank_key = (
        f"home:rank:v1:{','.join(sorted(languages))}:{int(adult_allowed(request.user))}"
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
            exclude_adult(
                Novel.objects.filter(pk__in=card_ids, is_dmca=False), request.user
            ),
            request.user,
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
    recently_updated_fresh = exclude_adult(
        recently_updated_fresh, request.user, "novel__"
    )
    recently_updated_cards = _in_order(
        recently_updated_fresh, rankings["recently_updated"]
    )

    # Get recent reviews (restricted to novels in the selected languages)
    recent_reviews_qs = Review.objects.select_related(
        "user", "novel__canonical_source"
    ).filter(novel__is_dmca=False)
    recent_reviews_qs = exclude_adult(recent_reviews_qs, request.user, "novel__")
    recent_reviews_qs = recent_reviews_qs.order_by("-created_at")
    if languages:
        recent_reviews_qs = recent_reviews_qs.filter(
            novel__in=NovelFromSource.objects.filter(language__in=languages).values(
                "novel"
            )
        )
    recent_reviews = recent_reviews_qs[:4]

    # "Recommended for you" (authenticated users with reading history only):
    # seed from the last five novels read, aggregate their similarities, and
    # exclude every novel the user already read. Anonymous visitors skip this
    # entirely, so the public home path is untouched.
    recommended_novels: list[Any] | QuerySet[Novel] = []
    if request.user.is_authenticated:
        from lncrawler_api.views.users_views import get_novel_recommendations

        # One ordered fetch serves both the similarity seeds (last five) and
        # the exclusion set (every novel already read).
        read_ids = list(
            ReadingHistory.objects.filter(user=request.user)
            .order_by("-last_read_at")
            .values_list("novel_id", flat=True)
        )
        if read_ids:
            recommended_novels = get_novel_recommendations(
                request.user,
                read_ids[:5],
                viewer=request.user,
                exclude_ids=read_ids,
                languages=languages,
            )

    # Serialize all the data
    return Response(
        HomePageSerializer(
            {
                "top_novels": top_novel_cards,
                "trending_novels": trending_novel_cards,
                "top_rated_novels": top_rated_novel_cards,
                "recently_added": recently_added_cards,
                "recently_updated": recently_updated_cards,
                "recent_reviews": recent_reviews,
                "recommended_novels": recommended_novels,
            },
            context=serializer_context,
        ).data
    )


# Schema fields for two NovelSerializer/HomePageSerializer method fields
# whose serializers import novels_serializers (reading lists directly,
# reviews through users_serializers): they cannot be referenced from
# novels_serializers at module load (circular import), so they are attached
# here, where every serializer module is already loaded.
NovelSerializer.get_reading_lists = extend_schema_field(  # type: ignore[method-assign]  # reading_lists_serializers imports novels_serializers
    ReadingListSerializer(many=True)
)(NovelSerializer.get_reading_lists)
HomePageSerializer.get_recent_reviews = extend_schema_field(  # type: ignore[method-assign]  # reviews_serializers imports novels_serializers through users_serializers
    ReviewSerializer(many=True, profile="card")
)(HomePageSerializer.get_recent_reviews)
