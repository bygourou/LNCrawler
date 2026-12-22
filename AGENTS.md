# AGENTS.md

Monorepo: `lncrawler-api/` (Django + Django Ninja), `lncrawler-crawler/` (source plugins),
`lncrawler-frontend/` (React/TS). **Before working in one of them, read its own `AGENTS.md`.**
Every `AGENTS.md` is capped at 50 lines (`check.sh` step `agents-md`): to add a rule,
merge or reorganize existing ones.

## Delegation
- Codebase exploration: delegate to the `explorer` subagent (Haiku). Do not read many files yourself.
- Applying an approved plan: delegate to the `implementer` subagent (Haiku).
- Reviewing the implementer's changes: delegate to the `reviewer` subagent (Haiku) first.
- Planning, design decisions, and the final call on the reviewer's findings: do these yourself (Opus).
- Parallel work: one worktree per branch, always off `dev`: `scripts/worktree.sh new <branch>` (venv,
  node_modules, git identity, hook ready). Merge with `scripts/merge-branch.sh <branch> --remove`
  (rebase, regenerate the client, every check; dev stays untouched if anything fails).

## Local stack
- Everything runs in docker behind nginx: the site at `http://lncrawler.test:8181`, the API at
  `http://api.lncrawler.test:8181` (not `localhost:8000`, so a bare Vite dev server cannot load data).
- The local containers hold dev data, not a copy of prod: for questions about prod, ask for the
  prod data (an admin page, an export) instead of drawing conclusions locally.
- Browser testing: use the Claude in Chrome extension (`mcp__claude-in-chrome__*`), not the Claude
  desktop browser pane, which blocks the cross-origin calls to `api.lncrawler.test`.

## Quality checks
No CI, by choice. Three local layers, fastest first:
- **Commit hook** (prek): ruff format/check --fix, oxlint on staged ts/tsx, OpenAPI schema + client
  regeneration (re-stage the result), file sanity guards.
  Install once per clone: `cd lncrawler-api && uv sync && uv run prek install`.
- **Agent post-edit hook** (`scripts/agent-post-edit.sh`): ruff+ty or oxlint on the edited file;
  findings come back in the tool result.
- **`scripts/check.sh`**: every step, PASS/FAIL/SKIP summary; `--fast` skips the test suites,
  `--only <step>` runs one. Run `--fast` before declaring work done, the full run before a release.

## Rules
- Conventions live in tools, not prose: ruff, mypy/ty, and custom rules in `ast-grep/rules/`.
  The error message explains the rule. A new rule is an error from day one: `check.sh` stays red
  until its count reaches 0.
- Fix the code. Never weaken a check or silence a rule to make something pass; ask the owner.
- Suppressions need a rule code **and** a reason: `# noqa: F401 -- this import registers the handler`,
  `# ast-grep-ignore: <rule-id> -- <reason>`. Unused suppressions are errors.
- Adding a convention = one commit: the rule (a ruff code with a comment in the root
  `pyproject.toml`, or one ast-grep YAML with `message`, `note` and tests) plus the fixes.
- Config: ruff in root `pyproject.toml`; mypy/ty/deptry and dev pins in `lncrawler-api/pyproject.toml`;
  hooks in `.pre-commit-config.yaml`; ast-grep in `sgconfig.yml`; oxlint in
  `lncrawler-frontend/.oxlintrc.json`. Skills for uv/ruff/ty are in `.agents/skills/`.
- Blame across the repo-wide format commit: `git config blame.ignoreRevsFile .git-blame-ignore-revs`.
