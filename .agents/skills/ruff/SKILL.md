---
name: ruff
description:
  Guide for using ruff, the fast Python linter and formatter. Use this when
  linting, formatting, or fixing Python code.
---

# ruff

Ruff lints and formats every Python file in the monorepo (`lncrawler-api`,
`lncrawler-crawler`). One config for both, no second one anywhere:
`[tool.ruff]` in the repo-root `pyproject.toml` (target py315, line-length 88,
explicit rule list). Version pinned: `ruff==0.17.7` in `lncrawler-api`'s dev
group.

## Run it

Always `uv run ruff` (or `lncrawler-api/.venv/bin/ruff`) so the version matches
`uv.lock`. Never `uvx ruff`: it resolves its own version.

```bash
cd lncrawler-api && uv run ruff check ../lncrawler-api ../lncrawler-crawler
cd lncrawler-api && uv run ruff format --check ../lncrawler-api ../lncrawler-crawler
scripts/check.sh --only ruff-check        # from repo root, PASS/FAIL summary
scripts/agent-post-edit.sh <file.py>      # per-file format + check --fix
```

## Order and scope

`ruff check --fix` before `ruff format`: fixes can reorder imports, formatting
then tidies the result. Scope both to the files you are editing -- a tree-wide
`ruff format .` buries the actual change in noise.

## Rules are pinned and off-limits

The rule list is explicit on purpose (the ruff 0.17 default set written out code
by code, plus DJ, S, PGH, BLE, T20, DTZ, RUF100) so a ruff upgrade cannot change
it silently. Never widen, narrow, ignore a rule or add a second config to make a
finding go away -- fix the code or ask the user.

- Suppressions carry a rule code **and** a reason:
  `# noqa: F401 -- importing this registers the handler`. Blanket `# noqa` fails
  PGH003/PGH004; an unused suppression fails RUF100.
- `S101` (assert) is allowed in tests only, via per-file-ignores.
- `**/migrations/**` is not linted or formatted.
- `ruff rule <CODE>` explains a finding.

## Unsafe fixes

`ruff check --fix` applies safe fixes. `--unsafe-fixes` also applies ones that
change behaviour -- preview with `--diff`, and check the rule's assumption
(`ruff rule <CODE>`) against the code before applying.

---

*Derived from [astral-sh/agent-plugins](https://github.com/astral-sh/agent-plugins)
(MIT, © Astral Software Inc. and contributors), trimmed to what this repo uses.*
