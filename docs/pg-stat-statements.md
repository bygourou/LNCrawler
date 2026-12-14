# Postgres statement statistics and slow-query log

Two always-on diagnostics, both set in the `db` service of
`docker-compose.yml`:

- `shared_preload_libraries=pg_stat_statements` — per-statement statistics
  (created in the database by migration `0149_pg_stat_statements`).
- `log_min_duration_statement=500ms` — every statement slower than 500 ms
  is written to the Postgres log (`docker compose logs db`); the container
  log is capped at 10 MB × 3 files (`logging:` in the compose file).

The preload only takes effect when the `db` container is recreated with
the new flags — until then the extension may exist, but querying
`pg_stat_statements` errors with "pg_stat_statements must be loaded via
shared_preload_libraries".
Statistics also reset on every server restart; on a fresh deploy, read
them after the database has served real traffic for a while.

## The 20 costliest statements

Ranked by total execution time since the last reset:

```sql
SELECT calls,
       round(total_exec_time::numeric, 1) AS total_ms,
       round(mean_exec_time::numeric, 2) AS mean_ms,
       rows,
       left(query, 120) AS query
FROM pg_stat_statements
ORDER BY total_exec_time DESC
LIMIT 20;
```

Run it against the app database, e.g.:
`docker exec lncrawler-db-1 psql -U postgres -d lncrawler`.
Statements are normalized (`$1`, `$2`, …), so one row aggregates every
call of the same shape.

## Resetting the statistics

```sql
SELECT pg_stat_statements_reset();
```

This zeroes all counters in the current database; the numbers then
accumulate from the moment of the reset. Reset after a deploy (or before
a load test) so the ranking reflects the period you mean to judge.

## Slow queries

`log_min_duration_statement=500ms` logs the full text of each statement
that crosses the threshold, with its duration, to the container log:

```bash
docker compose logs db | grep "duration:"
```

Note the threshold is per statement, not per page load: a view running
fifty 20 ms queries stays invisible here — that pattern shows up in the
`pg_stat_statements` ranking above instead.
