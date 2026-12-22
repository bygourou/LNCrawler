#!/usr/bin/env bash
# Ready-to-use git worktrees in ../lncrawler-worktrees/<name>.
#
#   scripts/worktree.sh new <branch> [<base>]   new branch off <base> (default: dev)
#   scripts/worktree.sh remove <branch>...      remove worktree, branch and test DBs
#
# `new` makes a worktree where every check works like in the main checkout:
#   - the main checkout's local git identity (user.name / user.email),
#   - lncrawler-api/.venv synced (`uv sync`: ruff, mypy, ty, ast-grep),
#   - lncrawler-frontend/node_modules linked to the main checkout's
#     (orval for the commit hook and api:sync, oxlint, tsc, vitest),
#   - the commit hook active (prek).
# Tests: scripts/run-api.sh test, from inside the worktree.
#
# `remove` refuses a branch that is not merged into dev (use git directly).
# Root-owned files left by older container runs are deleted through the API
# image, so no sudo is needed.
set -euo pipefail

MAIN="$(git -C "$(dirname "${BASH_SOURCE[0]}")" worktree list --porcelain | sed -n '1s/^worktree //p')"
WT_ROOT="$(dirname "$MAIN")/lncrawler-worktrees"

dir_of() { echo "$WT_ROOT/${1//\//-}"; }

cmd_new() {
    local branch="$1" base="${2:-dev}" dir
    dir="$(dir_of "$branch")"
    git -C "$MAIN" worktree add -q -b "$branch" "$dir" "$base"
    for key in user.name user.email; do
        value="$(git -C "$MAIN" config --local "$key" || true)"
        [ -z "$value" ] || git -C "$dir" config "$key" "$value"
    done
    ln -s "$MAIN/lncrawler-frontend/node_modules" "$dir/lncrawler-frontend/node_modules"
    (cd "$dir/lncrawler-api" && uv sync -q)
    echo "$dir"
}

drop_test_dbs() {
    local name="$1" db
    command -v docker >/dev/null || return 0
    for db in $(docker exec lncrawler-db-1 psql -U postgres -d postgres -tAc \
        "select datname from pg_database where datname like 'test_lncrawler\_${name}%'" 2>/dev/null); do
        docker exec lncrawler-db-1 psql -U postgres -d postgres -qc "DROP DATABASE \"$db\" WITH (FORCE)" >/dev/null
    done
}

cmd_remove() {
    local branch dir name
    for branch in "$@"; do
        dir="$(dir_of "$branch")"
        if git -C "$MAIN" rev-parse -q --verify "refs/heads/$branch" >/dev/null &&
            ! git -C "$MAIN" merge-base --is-ancestor "$branch" dev; then
            echo "worktree.sh: $branch is not merged into dev, skipped" >&2
            continue
        fi
        if [ -d "$dir" ] && [ -n "$(find "$dir" ! -user "$(id -u)" -print -quit 2>/dev/null)" ]; then
            docker run --rm -v "$dir:/wt" --entrypoint sh lncrawler-api -c \
                "find /wt ! -user $(id -u) -exec rm -rf {} +" 2>/dev/null || true
        fi
        git -C "$MAIN" worktree remove --force "$dir" 2>/dev/null || rm -rf "$dir"
        git -C "$MAIN" worktree prune
        git -C "$MAIN" branch -q -D "$branch" 2>/dev/null || true
        name="$(basename "$dir" | tr -c 'a-zA-Z0-9\n' '_' | tr 'A-Z' 'a-z')"
        drop_test_dbs "$name"
        echo "removed $branch"
    done
}

case "${1:-}" in
    new) shift; [ $# -ge 1 ] || exit 2; cmd_new "$@" ;;
    remove) shift; [ $# -ge 1 ] || exit 2; cmd_remove "$@" ;;
    *) sed -n '2,17p' "$0" >&2; exit 2 ;;
esac
