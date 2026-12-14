#!/usr/bin/env bash
# Local quality checks for the whole monorepo. There is no CI by choice:
# this script (scripts/check.sh, repo root) is the test suite.
#
#   scripts/check.sh              run every step, even if some fail
#   scripts/check.sh --fast       same, but skip the test suites
#   scripts/check.sh --only mypy  run a single step
#
# Steps (in order):
#   ruff-format      ruff format --check            (api + crawler)
#   ruff-check       ruff check                     (api + crawler)
#   mypy             mypy (strict, django-stubs)    (api + lncrawl + sources)
#   ty               ty check                       (api + lncrawl + sources)
#   deptry           deptry . ../lncrawler-crawler  (from lncrawler-api/)
#   django           docker exec: manage.py check, check --deploy,
#                    makemigrations --check --dry-run
#   openapi          npm run api:check (host only, no Docker): spectacular
#                    --validate --fail-on-warn, then committed openapi.yaml +
#                    src/generated/api/ must match a fresh regeneration
#   frontend-lint    npm run lint        (lncrawler-frontend/)
#   frontend-typecheck npm run typecheck (lncrawler-frontend/)
#   bundle-size      npm run bundle:check (vite build into a temp outDir,
#                    then size-limit gzip budgets; dist/ untouched; runs
#                    under --fast, SKIP without node_modules)
#   frontend-test    npm test            (skipped by --fast)
#   backend-test     docker exec: manage.py test --parallel 4 --keepdb
#                    (skipped by --fast)
#   ast-grep         ast-grep scan + test + suppression-format grep
#                    (api + crawler + frontend/src)
#   agents-md        every AGENTS.md is at most 50 lines
#
# Docker steps print SKIP (not FAIL) when the lncrawler-api-1 container is
# not running. Exit code is non-zero if any step FAILs. A summary table is
# printed at the end.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
API_DIR="$ROOT/lncrawler-api"
FE_DIR="$ROOT/lncrawler-frontend"
VENV="$API_DIR/.venv"
CONTAINER="lncrawler-api-1"

FAST=0
ONLY=""

usage() {
    echo "Usage: $0 [--fast] [--only <step>]" >&2
    echo "Steps: ruff-format ruff-check mypy ty deptry django openapi frontend-lint frontend-typecheck bundle-size frontend-test backend-test ast-grep agents-md" >&2
}

while [ $# -gt 0 ]; do
    case "$1" in
        --fast) FAST=1; shift ;;
        --only)
            [ $# -ge 2 ] || { usage; exit 2; }
            ONLY="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "check.sh: unknown argument: $1" >&2; usage; exit 2 ;;
    esac
done

# name -> result (PASS/FAIL/SKIP), in run order
RESULTS_NAMES=()
RESULTS_STATUS=()

record() {
    RESULTS_NAMES+=("$1")
    RESULTS_STATUS+=("$2")
}

selected() {
    [ -z "$ONLY" ] || [ "$ONLY" = "$1" ]
}

run_step() {
    # $1 = step name, rest = command to run. Records PASS/FAIL.
    local name="$1"; shift
    selected "$name" || return 0
    echo
    echo "=== $name ==="
    echo "+ $*"
    if "$@"; then
        record "$name" PASS
    else
        record "$name" FAIL
    fi
}

skip_step() {
    # $1 = step name, $2 = reason
    selected "$1" || return 0
    echo
    echo "=== $1 ==="
    echo "SKIP: $2"
    record "$1" SKIP
}

docker_running() {
    command -v docker >/dev/null 2>&1 || return 1
    [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" = "true" ]
}

# ---------------------------------------------------------------- ruff ---

if [ ! -x "$VENV/bin/ruff" ]; then
    skip_step ruff-format "no venv at $VENV (run: cd lncrawler-api && uv sync)"
    skip_step ruff-check "no venv at $VENV (run: cd lncrawler-api && uv sync)"
else
    run_step ruff-format "$VENV/bin/ruff" format --check "$API_DIR" "$ROOT/lncrawler-crawler"
    run_step ruff-check "$VENV/bin/ruff" check "$API_DIR" "$ROOT/lncrawler-crawler"
fi

# ---------------------------------------------------------------- mypy ---
# mypy is the reference type checker (strict mode + django-stubs plugin,
# configured in lncrawler-api/pyproject.toml). The Django plugin imports
# api_project.settings, which reads SECRET_KEY from the environment with
# no default -- Django does not need a database connection to load its
# settings module, so a dummy value is enough (and an exported value wins
# over any local .env, see load_dotenv() in settings.py).
if [ ! -x "$VENV/bin/mypy" ]; then
    skip_step mypy "no venv at $VENV (run: cd lncrawler-api && uv sync)"
elif selected mypy; then
    echo
    echo "=== mypy ==="
    echo "+ (cd lncrawler-api && SECRET_KEY=<dummy> .venv/bin/mypy)"
    if (cd "$API_DIR" && SECRET_KEY="dummy-local-check-not-a-secret" "$VENV/bin/mypy"); then
        record mypy PASS
    else
        record mypy FAIL
    fi
fi

# ------------------------------------------------------------------ ty ---

if [ ! -x "$VENV/bin/ty" ]; then
    skip_step ty "no venv at $VENV (run: cd lncrawler-api && uv sync)"
elif selected ty; then
    echo
    echo "=== ty ==="
    echo "+ (cd lncrawler-api && .venv/bin/ty check . ../lncrawler-crawler/lncrawl ../lncrawler-crawler/sources)"
    # ty is configured in lncrawler-api/pyproject.toml ([tool.ty]) and
    # discovers that project from this directory; the crawler paths are
    # outside it, hence the explicit arguments (its imports resolve via
    # environment.extra-paths = ["../lncrawler-crawler"]).
    if (cd "$API_DIR" && "$VENV/bin/ty" check . ../lncrawler-crawler/lncrawl ../lncrawler-crawler/sources); then
        record ty PASS
    else
        record ty FAIL
    fi
fi

# --------------------------------------------------------------- deptry ---

if [ ! -x "$VENV/bin/deptry" ]; then
    skip_step deptry "no venv at $VENV (run: cd lncrawler-api && uv sync)"
elif selected deptry; then
    echo
    echo "=== deptry ==="
    echo "+ (cd lncrawler-api && .venv/bin/deptry . ../lncrawler-crawler)"
    if (cd "$API_DIR" && "$VENV/bin/deptry" . ../lncrawler-crawler); then
        record deptry PASS
    else
        record deptry FAIL
    fi
fi

# --------------------------------------------------------------- Django ---
# Runs in the running API container (see AGENTS.md "Local stack"): the API
# is not reachable from the host venv on localhost:8000.
#
# `check --deploy` is run with DEBUG=False forced for that one command:
# with the dev stack's DEBUG=True the deploy checks are meaningless, and
# settings.py branches on DEBUG (secure cookies, CSRF middleware, ...).
# The container's real SECRET_KEY / SITE_URL are inherited from its
# environment, so the key-strength and ALLOWED_HOSTS checks test the real
# values. Remaining warnings (HSTS, SSL redirect) are expected locally --
# they describe django defaults that the *.test dev stack does not want --
# but *errors* still fail the step.

if ! selected django; then
    :
elif ! docker_running; then
    skip_step django "container $CONTAINER is not running (docker compose up -d)"
else
    echo
    echo "=== django ==="
    django_ok=1
    for args in "check" "check --deploy" "makemigrations --check --dry-run"; do
        # shellcheck disable=SC2086 -- word splitting of $args is intended
        set -- $args
        extra_env=()
        if [ "$1" = "check" ] && [ "${2:-}" = "--deploy" ]; then
            extra_env=(-e "DEBUG=False")
        fi
        echo "+ docker exec -e LOG_LEVEL=INFO ${extra_env[*]:-} $CONTAINER python manage.py $args"
        # Intentional word splitting of $args (fixed list above).
        # shellcheck disable=SC2086
        if ! docker exec -e LOG_LEVEL=INFO "${extra_env[@]}" "$CONTAINER" python manage.py $args; then
            django_ok=0
        fi
    done
    if [ "$django_ok" = 1 ]; then record django PASS; else record django FAIL; fi
fi

# ------------------------------------------------------------- frontend ---
# Uses the Node pinned in lncrawler-frontend/.nvmrc via nvm when available;
# NODE_ENV=development is forced (the container image is irrelevant here).

frontend_setup() {
    # Switch this shell to the Node pinned in lncrawler-frontend/.nvmrc,
    # when nvm and that Node are installed. Best effort only: if either is
    # missing, keep whatever node is on PATH (npm will warn about engines).
    # nvm is a shell function, so it must be loaded and used in this shell
    # (a subshell's `nvm use` would not affect later steps).
    if [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then
        # shellcheck disable=SC1091
        . "${NVM_DIR:-$HOME/.nvm}/nvm.sh" >/dev/null 2>&1 || true
        if command -v nvm >/dev/null 2>&1; then
            # `nvm use` reads .nvmrc in the current directory and updates
            # this shell's PATH; ignore failure (pinned Node not installed).
            _saved_pwd="$PWD"
            cd "$FE_DIR" || true
            nvm use --silent >/dev/null 2>&1 || true
            cd "$_saved_pwd" || true
            unset _saved_pwd
        fi
    fi
    export NODE_ENV=development
}

run_frontend() {
    # $1 = step name, $2 = npm script
    local name="$1" script="$2"
    selected "$name" || return 0
    if [ ! -d "$FE_DIR/node_modules" ]; then
        skip_step "$name" "no $FE_DIR/node_modules (run: cd lncrawler-frontend && npm ci)"
        return 0
    fi
    echo
    echo "=== $name ==="
    echo "+ (cd lncrawler-frontend && NODE_ENV=development npm run $script)  [node: $(command -v node 2>/dev/null || echo none)]"
    if (cd "$FE_DIR" && NODE_ENV=development npm run "$script"); then
        record "$name" PASS
    else
        record "$name" FAIL
    fi
}

frontend_setup
run_frontend frontend-lint lint
run_frontend frontend-typecheck typecheck
run_frontend bundle-size bundle:check
if [ "$FAST" = 1 ]; then
    skip_step frontend-test "--fast: tests skipped"
else
    run_frontend frontend-test test
fi

# ------------------------------------------------------------- openapi ---
# Host only, no Docker, no SKIP. `api:check` (scripts/api.mjs check) runs
# drf-spectacular --validate --fail-on-warn through uv in lncrawler-api/ and
# Orval into temporary paths, then fails if the committed
# lncrawler-api/openapi.yaml or src/generated/api/ differ from that fresh
# regeneration. The commit hook `openapi` regenerates the same files
# (.pre-commit-config.yaml). Needs uv and the frontend node_modules.

if selected openapi; then
    echo
    echo "=== openapi ==="
    echo "+ (cd lncrawler-frontend && NODE_ENV=development npm run api:check)"
    if (cd "$FE_DIR" && NODE_ENV=development npm run api:check); then
        record openapi PASS
    else
        record openapi FAIL
    fi
fi

# ---------------------------------------------------------- backend tests ---
# As documented in AGENTS.md: inside the running API container, 4 workers
# (8 gets OOM-killed at the container memory limit), --keepdb to reuse the
# test database. LOG_LEVEL=INFO keeps dev-settings SQL DEBUG noise down.

if ! selected backend-test; then
    :
elif [ "$FAST" = 1 ]; then
    skip_step backend-test "--fast: tests skipped"
elif ! docker_running; then
    skip_step backend-test "container $CONTAINER is not running (docker compose up -d)"
else
    echo
    echo "=== backend-test ==="
    echo "+ docker exec -e LOG_LEVEL=INFO $CONTAINER python manage.py test lncrawler_api auth_app --parallel 4 --keepdb"
    if docker exec -e LOG_LEVEL=INFO "$CONTAINER" python manage.py test lncrawler_api auth_app --parallel 4 --keepdb; then
        record backend-test PASS
    else
        record backend-test FAIL
    fi
fi

# ------------------------------------------------------------- ast-grep ---
# Custom rules live in ast-grep/rules/ (sgconfig.yml at the repo root).
# Suppression format is enforced here, not by ast-grep itself (which only
# checks that a rule id is present):
#   ast-grep-ignore: <rule-id>[, <rule-id>...] -- <reason>
# ast-grep test exits non-zero when there are no test files yet, so it is
# skipped until the first rule test lands.

if [ ! -x "$VENV/bin/ast-grep" ]; then
    skip_step ast-grep "no venv at $VENV (run: cd lncrawler-api && uv sync)"
elif selected ast-grep; then
    echo
    echo "=== ast-grep ==="
    ast_grep_ok=1
    echo "+ (cd $ROOT && ast-grep scan --error=unused-suppression --error=no-suppress-all lncrawler-api lncrawler-crawler lncrawler-frontend/src)"
    if ! (cd "$ROOT" && "$VENV/bin/ast-grep" scan --error=unused-suppression --error=no-suppress-all lncrawler-api lncrawler-crawler lncrawler-frontend/src); then
        ast_grep_ok=0
    fi
    if [ -n "$(find "$ROOT/ast-grep/tests" -name '*.yml' -o -name '*.yaml' 2>/dev/null | head -n 1)" ]; then
        echo "+ (cd $ROOT && ast-grep test)"
        if ! (cd "$ROOT" && "$VENV/bin/ast-grep" test); then
            ast_grep_ok=0
        fi
    else
        echo "SKIP: ast-grep test (no test files in ast-grep/tests/)"
    fi
    echo "+ grep ast-grep-ignore suppressions carry '<rule-id>[, ...] -- <reason>'"
    bad_suppressions="$(grep -rnI --exclude-dir=.venv --exclude-dir=node_modules --exclude-dir=.git 'ast-grep-ignore' "$ROOT/lncrawler-api" "$ROOT/lncrawler-crawler" "$ROOT/lncrawler-frontend/src" 2>/dev/null | grep -vE 'ast-grep-ignore:[[:space:]]*[A-Za-z0-9_-]+([[:space:]]*,[[:space:]]*[A-Za-z0-9_-]+)*[[:space:]]+--[[:space:]]+[^[:space:]]' || true)"
    if [ -n "$bad_suppressions" ]; then
        echo "$bad_suppressions"
        ast_grep_ok=0
    fi
    if [ "$ast_grep_ok" = 1 ]; then record ast-grep PASS; else record ast-grep FAIL; fi
fi

# ------------------------------------------------------------ agents-md ---
# Every AGENTS.md (tracked or new) stays short: it is context every agent
# reads. To add a rule to a full file, merge or reorganize existing ones.

if selected agents-md; then
    echo
    echo "=== agents-md ==="
    echo "+ every AGENTS.md is at most 50 lines"
    agents_ok=1
    while IFS= read -r agents_file; do
        [ -n "$agents_file" ] || continue
        agents_lines=$(wc -l < "$ROOT/$agents_file")
        if [ "$agents_lines" -gt 50 ]; then
            echo "$agents_file: $agents_lines lines (max 50)"
            agents_ok=0
        fi
    done < <(cd "$ROOT" && git ls-files --cached --others --exclude-standard '*AGENTS.md' 2>/dev/null | grep -v 'node_modules/' || true)
    if [ "$agents_ok" = 1 ]; then record agents-md PASS; else record agents-md FAIL; fi
fi

# -------------------------------------------------------------- summary ---

echo
echo "=== Summary ==="
printf '%-20s %s\n' "STEP" "RESULT"
failures=0
for i in "${!RESULTS_NAMES[@]}"; do
    printf '%-20s %s\n' "${RESULTS_NAMES[$i]}" "${RESULTS_STATUS[$i]}"
    if [ "${RESULTS_STATUS[$i]}" = "FAIL" ]; then
        failures=$((failures + 1))
    fi
done

if [ "$failures" -gt 0 ]; then
    echo "check.sh: $failures step(s) FAILED"
    exit 1
fi
echo "check.sh: all executed steps passed"
exit 0
