# Postgres statement statistics and slow-query log

Two always-on diagnostics, both set in the `db` service of
`docker-compose.yml`:

- `shared_preload_libraries=pg_stat_statements` — per-statement statistics
  (created in the database by migration `0149_pg_stat_statements`).
- `log_min_duration_statement=500ms` — every statement slower than 500 ms
  is written to the Postgres log (`docker compose logs db`); the container
  log is capped at 10 MB × 3 files (`logging:` in the compose file).
  Bind parameter values are not logged (`log_parameter_max_length=0`,
  `log_parameter_max_length_on_error=0`) — see "Slow queries" below for
  why statement text can still contain values.

Deploy (the two steps are order-insensitive — the extension can be
created before or after the preload takes effect): pull the branch,
then `docker compose up -d db` and run the migrations
(`docker compose run --rm --no-deps api python manage.py migrate`).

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

Privacy: `log_parameter_max_length=0` stops Postgres from logging
server-side bind parameters (`DETAIL: Parameters: $2 = '…'`), but it
cannot scrub the statement text itself. Django here binds parameters
client-side (psycopg `ClientCursor` is the default; `settings.py` sets
no `server_side_binding`), so a value such as an email address is
inlined as a literal in the logged statement — verified on an ephemeral
Postgres 18 with both binding modes. Treat the db container log as
sensitive: it may contain literal values from statement text, so never
paste it unredacted into an issue, chat or commit. That is the same
principle as `api_project/redaction.py`: anything that reaches a log
line is assumed potentially public, so scrub it before sharing.
