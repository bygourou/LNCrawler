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

## Quality checks

All checks are local (no CI, by choice). Three layers, fastest first:

- **Commit hook** (prek, fast only): `ruff format`, `ruff check --fix`,
  oxlint on staged ts/tsx, whitespace/EOF, YAML/JSON/TOML sanity,
  large-file and `.env` guards. Install once per clone:
  `cd lncrawler-api && uv run prek install` (needs `uv sync` for the venv
  binaries first). No mypy/tsc/tests in hooks -- those are manual.
- **Agent hook**: after an agent edits a Python/TS file, ruff+ty (Python)
  or oxlint (TS) run on just that file (`scripts/agent-post-edit.sh`) and
  the findings come back in the tool result. Tool-config files
  (pyproject/uv.lock, hook and check scripts, .oxlintrc/tsconfig, agent
  settings, ...) are protected: agents must ask you before editing them.
- **`scripts/check.sh`** (repo root): everything, prints a PASS/FAIL/SKIP
  summary and runs all steps even if one fails. `--fast` skips the test
  suites, `--only <step>` runs one step (names: `ruff-format`,
  `ruff-check`, `mypy`, `ty`, `deptry`, `django`, `frontend-lint`,
  `frontend-typecheck`, `frontend-test`, `backend-test`). Docker steps
  SKIP when the `lncrawler-api-1` container is not running.

Run `scripts/check.sh --fast` before declaring work done, and the full
`scripts/check.sh` before a release. Expected today: the checks report
the pre-existing backlog (ruff/mypy/ty/deptry findings) -- new code must
not add findings beyond it.

Rules:

- **mypy strict (with django-stubs) is the reference type checker.**
  ty must also pass, but ty never replaces mypy.
- No blanket suppressions: `# noqa`/`# type: ignore`/`# ty: ignore`
  always need a rule code **and** a reason comment
  (`# noqa: F401 -- this import registers the handler`). Unused
  suppressions are errors (RUF100, mypy `warn_unused_ignores`).
- Never edit a tool config, weaken a check, or silence a rule to make
  something pass -- fix the code, or ask the owner.
- Config locations: ruff in repo-root `pyproject.toml` (explicit pinned
  rule list), mypy/ty/deptry + dev pins in `lncrawler-api/pyproject.toml`,
  hooks in `.pre-commit-config.yaml`, frontend oxlint in
  `lncrawler-frontend/.oxlintrc.json`. Skills for uv/ruff/ty are in
  `.agents/skills/`.
- Blame across the upcoming repo-wide format commit:
  `git config blame.ignoreRevsFile .git-blame-ignore-revs`.
