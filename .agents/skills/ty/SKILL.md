---
name: ty
description:
  Guide for using ty, the fast Python type checker. Use this when type checking
  Python code.
---

# ty

ty is the fast type checker behind the editor and the agent post-edit hook.

**In this project mypy (strict, django-stubs, in `lncrawler-api/pyproject.toml`)
is the reference type checker. Both must pass (`scripts/check.sh` runs both), so
ty being quieter is never a reason to drop or silence a mypy finding, and mypy
never excuses a ty one.**

Pinned `ty==1.4.0`. Config is `[tool.ty.*]` in `lncrawler-api/pyproject.toml`:
Python 3.15, `python = ".venv"`, `extra-paths = ["../lncrawler-crawler"]` so
`import lncrawl...` resolves, plus a `missing-attribute = "warn"` override for
`lncrawler_api/tests/**`.

## Run it

Always `uv run ty` (or the venv binary) so the version matches `uv.lock`. Never
`uvx ty`.

```bash
cd lncrawler-api && uv run ty check . ../lncrawler-crawler/lncrawl ../lncrawler-crawler/sources
cd lncrawler-api && uv run ty check path/to/file.py   # single file, what the agent hook runs
scripts/check.sh --only ty                            # from repo root
```

## The config is off-limits

Rule levels, per-file overrides and the Python version live in the API's
`pyproject.toml`. Do not pass `--error` / `--warn` / `--ignore` /
`--python-version`, and do not add a `ty.toml`. Ask the user before touching the
config.

## Suppressions

Fix the type error; do not add an ignore comment. If one is genuinely
unavoidable, use the narrowest form with a reason comment and expect review:

```python
x = undefined_var  # ty: ignore[unresolved-reference]  -- re-exported dynamically
```

Never a blanket `ty: ignore`, and never `# type: ignore` for a ty finding --
mypy strict is the reference and does not read `ty: ignore` comments.

---

*Derived from [astral-sh/agent-plugins](https://github.com/astral-sh/agent-plugins)
(MIT, © Astral Software Inc. and contributors), trimmed to what this repo uses.*
