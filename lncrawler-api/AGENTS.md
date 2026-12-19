# lncrawler-api

Django + Django Ninja API. Python tooling (ruff, mypy, ty, deptry, ast-grep) runs from this venv:
`uv run …` or `.venv/bin/…` (see the uv/ruff/ty skills).

## Types
- mypy strict (with django-stubs) is the reference type checker. ty must also pass, but ty
  never replaces mypy.
- Changing an API shape: the commit hook regenerates the committed schema and the frontend client
  (re-stage them). By hand: `npm run api:sync` (in lncrawler-frontend/); check.sh `openapi` verifies.
- New endpoints go in Django Ninja routers (`lncrawler_api/routers/<domain>.py` with a module-level
  `router = Router()` — auto-discovered (sorted, `_*` skipped) by `routers/__init__.py`, no registry
  edit; schemas in `lncrawler_api/schemas/<domain>.py`, shared ones in `schemas/core.py`). Ninja is the only API framework.

## Database
- After a migration, apply it in the container: `docker exec lncrawler-api-1 python manage.py migrate`.
- Prefix a management-command run with `-e LOG_LEVEL=INFO` (`docker exec -e LOG_LEVEL=INFO
  lncrawler-api-1 …`): at DEBUG the dev settings log every SQL statement.

## Tests
Django test runner on Postgres, inside the running container (~1871 tests, ~85 s):

```bash
docker exec lncrawler-api-1 python manage.py test lncrawler_api auth_app --parallel 4 --keepdb
```

- Subset: pass a dotted label, e.g. `lncrawler_api.tests.test_tags`. Slowest: `--durations 20`.
- Queryguard fails N+1s in tests (`QUERYGUARD` in settings, default thresholds plus `small_repeat_threshold: 2`, `mode: fail`); an unused ignore rule fails only full runs (both apps or no labels) — subset runs still fail on findings, and `--queryguard-mode warn` triages them.
- Set `API_MEM_LIMIT=2g` and `API_TEST_DEPS=true` (tblib: parallel failures get reported) in `.env`,
  then `docker compose build api`. Keep `--parallel 4`: with 8 workers some get OOM-killed and
  the run dies as `_init_worker failed` / `database test_lncrawler_9 does not exist`.
- Concurrent runs: give each its own test DB with `-e POSTGRES_DB=lncrawler_<x>`.
- `--keepdb` workers reuse clones whose schema is frozen. Drop the test databases after a crashed
  run, after editing/deleting/reordering a migration, or if the schema looks stale:
  `for db in $(docker exec lncrawler-db-1 psql -U postgres -d postgres -tAc "select datname from
  pg_database where datname like 'test_lncrawler%'"); do docker exec lncrawler-db-1 psql -U
  postgres -d postgres -c "DROP DATABASE \"$db\" WITH (FORCE)"; done`
