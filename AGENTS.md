# AGENTS.md

## Delegation
- Codebase exploration: delegate to the `explorer` subagent (Haiku). Do not read many files yourself.
- Applying an approved plan: delegate to the `implementer` subagent (Haiku).
- Reviewing the implementer's changes: delegate to the `reviewer` subagent (Haiku) first.
- Planning, design decisions, and the final call on the reviewer's findings: do these yourself (Opus).

## Local database is dev data, not prod
The local containers (`lncrawler-api-1`, its Postgres) hold dev data, not a copy of prod. Do not treat
row counts or contents as what prod has. When the question is
about prod, ask for the prod data (an admin page, an export) instead of drawing conclusions locally.

## Local stack
Everything runs in docker behind nginx: the site at `http://lncrawler.test:8181`, the API at
`http://api.lncrawler.test:8181`. The API is not reachable on `localhost:8000`, so a bare Vite dev server cannot load data.
- After a frontend change, rebuild the frontend container to see it: `docker compose up -d --build --no-deps frontend`.
- After a migration, apply it in the API container: `docker exec lncrawler-api-1 python manage.py migrate`.

## Testing in a browser
Use the Claude in Chrome extension (the user's Chromium, `mcp__claude-in-chrome__*` tools), not the Claude desktop browser pane.
The pane blocks cross-origin requests, so the site at `lncrawler.test` cannot reach `api.lncrawler.test` there.

## Running the backend tests
Run them inside the running API container (Django test runner, Postgres):

```bash
docker exec lncrawler-api-1 python manage.py test lncrawler_api auth_app --parallel 4 --keepdb
```

- Set `API_MEM_LIMIT=2g` in `.env` on a dev box: the api container's §12.2 budget (1 GB) cannot
  hold the parallel test suite. Even at 2 GB use `--parallel 4`, not 8: eight workers get
  OOM-killed (`oom_kill` in the container), and Django then respawns a worker whose
  `test_lncrawler_N` clone was never created, so the run dies as `_init_worker failed` /
  `database test_lncrawler_9 does not exist`. Four workers run the whole suite (~1871 tests) in
  ~85 s.
- A crashed `--parallel` run leaves its `test_lncrawler_N` clones half-migrated and the next run
  reuses them verbatim: drop `test_lncrawler*` before trusting (or debugging) the run after a
  crash. A *failing* test still crashes the runner itself (no `tblib`), so use `--parallel 1`
  to see which one.
- ~85 s for the full suite. `--keepdb` reuses the test database between runs. New migrations are still applied; drop it after editing or deleting an existing migration, or if the schema looks stale.
- To run a subset, pass a dotted label instead of the apps, e.g. `lncrawler_api.tests.test_tags`.
- Add `--durations 20` to list the slowest tests.
- After adding or reordering a migration, drop the test databases before a
  `--parallel --keepdb` run: the workers reuse clones whose schema is frozen when they were
  created, and with no `tblib` in the image a red run reports hundreds of unnamed errors
  instead of the cause. `for db in $(docker exec lncrawler-db-1 psql -U postgres -d postgres
  -tAc "select datname from pg_database where datname like 'test_lncrawler%'"); do docker exec
  lncrawler-db-1 psql -U postgres -d postgres -c "DROP DATABASE \"$db\" WITH (FORCE)"; done`
- Prefix a management-command run with `-e LOG_LEVEL=INFO` (`docker exec -e LOG_LEVEL=INFO
  lncrawler-api-1 …`): the dev settings log every SQL statement at DEBUG, which buries the
  command's own output.
