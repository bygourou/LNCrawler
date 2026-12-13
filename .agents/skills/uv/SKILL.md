---
name: uv
description:
  Guide for using uv, the Python package and project manager. Use this when
  working with the Python environment, dependencies or tools of this repo.
---

# uv

uv manages `lncrawler-api/` only: its `pyproject.toml`, its committed
`uv.lock`, and the host venv `lncrawler-api/.venv` (Python 3.15,
`[tool.uv] package = false`). There is no uv project at the repo root -- the
root `pyproject.toml` carries only the shared `[tool.ruff]` config, so never run
uv there.

## Everyday commands

```bash
cd lncrawler-api
uv sync                        # deps + dev tools into .venv
uv run <cmd>                   # run with the versions in uv.lock
uv add --dev 'tool==x.y.z'     # dev tool, exact pin
uv lock                        # after editing pyproject.toml
uv add <pkg>                   # runtime dep -- ask the user first
```

`[project].dependencies` is not agent-editable; adding a runtime dependency needs
the user's go-ahead. Quality tools go in `[dependency-groups] dev` with exact
pins (ruff, mypy + django-stubs, ty, deptry, prek, django-upgrade, stubs). The
Dockerfile installs with `uv sync --locked --no-dev --no-install-project`, so dev
tools never reach the image -- never move one into `[project].dependencies`.

## Host venv vs running container

uv and `.venv` are for host-side work: linting, type checking, dependency
changes. Anything that touches the Django app, database, migrations or the test
suite runs inside the running container, not in the host venv:

```bash
docker exec lncrawler-api-1 python manage.py migrate
docker exec lncrawler-api-1 python manage.py test lncrawler_api auth_app --parallel 4 --keepdb
```

## Not for this repo

- `pip`, `pip-tools`, `requirements.txt` -- none exist here, and none may be
  introduced.
- `python -m venv` / manual `activate` -- `uv run` handles the env.
- `uvx` -- it resolves its own tool versions; we pin everything in `uv.lock`.
- `uv format` / `uv check` -- we call `uv run ruff` and `uv run ty` / `uv run mypy`
  directly, which is why those pins matter.

Full gate: `scripts/check.sh` from the repo root (see AGENTS.md "Quality checks").

---

*Derived from [astral-sh/agent-plugins](https://github.com/astral-sh/agent-plugins)
(MIT, © Astral Software Inc. and contributors), trimmed to what this repo uses.*
