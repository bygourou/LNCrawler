"""Projected novel rankings used by search sorts, and the per-name novel counts.

Novel.rank_* columns hold each novel's summed source views, average rating and
latest chapter update. They are refreshed here by the refresh_novel_rankings
scheduler task, so the values can be up to one scheduler interval stale. Tag.novel_count and Author.novel_count are refreshed the same way
by refresh_name_counts, for the autocomplete; that refresh also runs the
genre vote, writing Tag.genre_sites/tag_sites/is_genre.
"""

from django.conf import settings
from django.db import connection

from ..models import (
    Author,
    ExternalSource,
    Novel,
    NovelFromSource,
    NovelRating,
    Tag,
    WeeklySourceView,
)


def refresh_novel_rankings() -> int:
    """Recompute Novel.rank_* in one set-based pass and return rows updated.

    Only rows whose values changed are written (keeps WAL/vacuum churn low).
    """
    novel = Novel._meta.db_table
    source = NovelFromSource._meta.db_table
    views = WeeklySourceView._meta.db_table
    rating = NovelRating._meta.db_table

    sql = f"""
        UPDATE {novel} n
        SET rank_total_views = x.tv,
            rank_week_views = x.wv,
            rank_avg_rating = x.ar,
            rank_last_update = x.lu
        FROM (
            SELECT n2.id,
                   COALESCE(s.tv, 0) AS tv,
                   COALESCE(w.wv, 0) AS wv,
                   COALESCE(r.ar, 0) AS ar,
                   s.lu AS lu
            FROM {novel} n2
            LEFT JOIN (
                SELECT novel_id, SUM(total_views) AS tv, MAX(last_chapter_update) AS lu
                FROM {source}
                GROUP BY novel_id
            ) s ON s.novel_id = n2.id
            LEFT JOIN (
                SELECT src.novel_id, SUM(v.views) AS wv
                FROM {views} v
                JOIN {source} src ON src.id = v.source_id
                WHERE v.granularity = %s AND v.day >= %s
                GROUP BY src.novel_id
            ) w ON w.novel_id = n2.id
            LEFT JOIN (
                SELECT novel_id, AVG(rating) AS ar
                FROM {rating}
                GROUP BY novel_id
            ) r ON r.novel_id = n2.id
        ) x
        WHERE n.id = x.id
          AND (n.rank_total_views, n.rank_week_views, n.rank_avg_rating, n.rank_last_update)
              IS DISTINCT FROM (x.tv, x.wv, x.ar, x.lu)
    """  # noqa: S608 -- table names from _meta.db_table; values parameterized
    with connection.cursor() as cursor:
        cursor.execute(sql, [WeeklySourceView.DAY, WeeklySourceView.window_start()])  # type: ignore[no-untyped-call]  # window_start is untyped in models (cross-group)
        return int(cursor.rowcount)


def refresh_name_counts() -> int:
    """Recompute Tag.novel_count and Author.novel_count, return rows updated.

    A count is the number of distinct novels with a source carrying the tag or
    author. It is not adult or DMCA filtered, and blocked authors are counted too
    (autocomplete hides them). Counts lag up to one refresh: tag merges, imports and
    other link changes show in the counts only after the next run, which the
    refresh_novel_rankings scheduler task does every 5 minutes. Names going to zero
    novels are set to 0. Only rows whose count changed are written. The genre
    vote (Tag.genre_sites/tag_sites/is_genre) runs here too and its updated
    rows are included in the returned total.
    """
    source = NovelFromSource._meta.db_table
    tag_updated = _refresh_name_count(
        Tag._meta.db_table,
        NovelFromSource.tags.through._meta.db_table,
        "tag_id",
        source,
    )
    author_updated = _refresh_name_count(
        Author._meta.db_table,
        NovelFromSource.authors.through._meta.db_table,
        "author_id",
        source,
    )
    genre_updated = _refresh_genre_vote()
    return tag_updated + author_updated + genre_updated


def _refresh_genre_vote() -> int:
    """Recompute Tag.genre_sites/tag_sites/is_genre in one UPDATE, return rows updated.

    Only voting sites count: an ExternalSource with at least one genre link
    and at least one tag link that is not a genre link anywhere on the site,
    across its sources. Per tag, genre_sites counts voting
    sites linking it as a genre on any novel, tag_sites counts voting sites
    linking it only as a tag (a site linking it both ways counts only as
    genre). Tags absent from voting sites fall back to 0/0/False.
    """
    tag = Tag._meta.db_table
    source = NovelFromSource._meta.db_table
    external = ExternalSource._meta.db_table
    genre_link = NovelFromSource.genres.through._meta.db_table
    tag_link = NovelFromSource.tags.through._meta.db_table
    min_sites = getattr(settings, "GENRE_MIN_SITES", 3)
    sql = f"""
        WITH voting AS (
            SELECT es.id
            FROM {external} es
            WHERE EXISTS (
                SELECT 1
                FROM {source} gs_src
                JOIN {genre_link} gl2 ON gl2.novelfromsource_id = gs_src.id
                WHERE gs_src.external_source_id = es.id
            )
            AND EXISTS (
                SELECT 1
                FROM {source} ts_src
                JOIN {tag_link} tl2 ON tl2.novelfromsource_id = ts_src.id
                WHERE ts_src.external_source_id = es.id
                  AND NOT EXISTS (
                      SELECT 1
                      FROM {genre_link} gl3
                      JOIN {source} gs3 ON gs3.id = gl3.novelfromsource_id
                      WHERE gl3.tag_id = tl2.tag_id AND gs3.external_source_id = es.id
                  )
            )
        )
        UPDATE {tag} t
        SET genre_sites = x.gs,
            tag_sites = x.ts,
            is_genre = x.ig
        FROM (
            SELECT t2.id,
                   COALESCE(g.cnt, 0) AS gs,
                   COALESCE(o.cnt, 0) AS ts,
                   (COALESCE(g.cnt, 0) >= %s AND COALESCE(g.cnt, 0) > COALESCE(o.cnt, 0)) AS ig
            FROM {tag} t2
            LEFT JOIN (
                SELECT gl.tag_id AS id, COUNT(DISTINCT s.external_source_id) AS cnt
                FROM {genre_link} gl
                JOIN {source} s ON s.id = gl.novelfromsource_id
                WHERE s.external_source_id IN (SELECT id FROM voting)
                GROUP BY gl.tag_id
            ) g ON g.id = t2.id
            LEFT JOIN (
                SELECT tl.tag_id AS id, COUNT(DISTINCT s.external_source_id) AS cnt
                FROM {tag_link} tl
                JOIN {source} s ON s.id = tl.novelfromsource_id
                WHERE s.external_source_id IN (SELECT id FROM voting)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM {genre_link} gl4
                      JOIN {source} gs2 ON gs2.id = gl4.novelfromsource_id
                      WHERE gl4.tag_id = tl.tag_id AND gs2.external_source_id = s.external_source_id
                  )
                GROUP BY tl.tag_id
            ) o ON o.id = t2.id
        ) x
        WHERE t.id = x.id
          AND (t.genre_sites, t.tag_sites, t.is_genre) IS DISTINCT FROM (x.gs, x.ts, x.ig)
    """  # noqa: S608 -- table names from _meta.db_table; values parameterized
    with connection.cursor() as cursor:
        cursor.execute(sql, [min_sites])
        return int(cursor.rowcount)


def _refresh_name_count(table: str, link: str, column: str, source: str) -> int:
    sql = f"""
        UPDATE {table} t
        SET novel_count = x.cnt
        FROM (
            SELECT t2.id, COALESCE(c.cnt, 0) AS cnt
            FROM {table} t2
            LEFT JOIN (
                SELECT l.{column} AS id, COUNT(DISTINCT s.novel_id) AS cnt
                FROM {link} l
                JOIN {source} s ON s.id = l.novelfromsource_id
                GROUP BY l.{column}
            ) c ON c.id = t2.id
        ) x
        WHERE t.id = x.id
          AND t.novel_count IS DISTINCT FROM x.cnt
    """  # noqa: S608 -- table/column names from _meta.db_table and internal callers; no values interpolated
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return int(cursor.rowcount)
