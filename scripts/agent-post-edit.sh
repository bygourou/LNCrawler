#!/usr/bin/env bash
# Fast post-edit feedback for agents (pi extension + Claude Code hook).
#
# Usage: scripts/agent-post-edit.sh <file>
#
#   .py under lncrawler-api/ or lncrawler-crawler/
#       ruff format, ruff check --fix, then ruff check + ty check on the
#       file (the venv in lncrawler-api/.venv, so versions match uv.lock)
#   .ts/.tsx under lncrawler-frontend/
#       oxlint on the file (local node_modules binary when present,
#       otherwise npx oxlint)
#
# Output is capped at ~4000 characters. Exit 0 = clean, 2 = findings
# remain (or the file/tool could not be handled). Other files: no-op, 0.
# Deliberately fast (<~2 s): no mypy here -- mypy strict is the reference
# checker and runs via scripts/check.sh.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$ROOT/lncrawler-api/.venv"
CAP=4000

[ $# -ge 1 ] || { echo "agent-post-edit: usage: $0 <file>" >&2; exit 2; }
FILE="$1"

# Resolve to an absolute path (relative paths are relative to the caller's cwd).
case "$FILE" in
    /*) ABS="$FILE" ;;
    *)  ABS="$PWD/$FILE" ;;
esac
# Normalise "." / ".." segments without requiring the file to exist yet
# (it always exists after an edit, but be forgiving).
ABS="$(python3 -c 'import os,sys; print(os.path.normpath(sys.argv[1]))' "$ABS" 2>/dev/null || echo "$ABS")"

emit() {
    # Print $1 truncated to ~$CAP chars.
    local text="$1"
    if [ "${#text}" -gt "$CAP" ]; then
        printf '%s\n... [truncated at %s chars]\n' "$(printf '%s' "$text" | head -c "$CAP")" "$CAP"
    else
        printf '%s\n' "$text"
    fi
}

case "$ABS" in
    "$ROOT"/lncrawler-api/*.py|"$ROOT"/lncrawler-crawler/*.py)
        if [ ! -x "$VENV/bin/ruff" ] || [ ! -x "$VENV/bin/ty" ]; then
            echo "agent-post-edit: venv tools missing under $VENV (run: cd lncrawler-api && uv sync)" >&2
            exit 2
        fi
        out=""
        # Auto-fix first; formatting/fix output is only shown on failure.
        fix_out="$("$VENV/bin/ruff" format "$ABS" 2>&1; "$VENV/bin/ruff" check --fix "$ABS" 2>&1)" || true
        check_out="$("$VENV/bin/ruff" check "$ABS" 2>&1)" && check_rc=0 || check_rc=$?
        # ty needs to run from lncrawler-api/ so it finds [tool.ty] there;
        # the crawler is reachable via environment.extra-paths.
        ty_out="$(cd "$ROOT/lncrawler-api" && "$VENV/bin/ty" check "$ABS" 2>&1)" && ty_rc=0 || ty_rc=$?
        out="ruff: $fix_out"$'\n'"ruff check:"$'\n'"$check_out"$'\n'"ty check:"$'\n'"$ty_out"
        emit "$out"
        if [ "$check_rc" -ne 0 ] || [ "$ty_rc" -ne 0 ]; then
            exit 2
        fi
        # ty prints "All checks passed!" on success; ruff check is silent-ish.
        exit 0
        ;;
    "$ROOT"/lncrawler-frontend/*.ts|"$ROOT"/lncrawler-frontend/*.tsx)
        if [ -x "$ROOT/lncrawler-frontend/node_modules/.bin/oxlint" ]; then
            # Normal path: project config (.oxlintrc.json, type-aware via
            # the local oxlint-tsgolint) fully applies.
            oxlint_out="$("$ROOT/lncrawler-frontend/node_modules/.bin/oxlint" "$ABS" 2>&1)" && oxlint_rc=0 || oxlint_rc=$?
        else
            # Fallback for a broken/absent local install: npx oxlint, but
            # the project config's type-aware rules need the local
            # oxlint-tsgolint binary, so use a minimal config instead
            # (default rules only -- better than nothing, and fast).
            # A proper `npm ci` in lncrawler-frontend restores the path above.
            mincfg="$(mktemp)"
            printf '{}' > "$mincfg"
            oxlint_out="$(cd "$ROOT/lncrawler-frontend" && npx --yes oxlint --config "$mincfg" "$ABS" 2>&1)" && oxlint_rc=0 || oxlint_rc=$?
            rm -f "$mincfg"
        fi
        emit "$oxlint_out"
        [ "$oxlint_rc" -eq 0 ] && exit 0 || exit 2
        ;;
    *)
        exit 0
        ;;
esac
