#!/usr/bin/env bash
# Merge a finished branch into dev, with every check, or leave dev untouched.
#
#   scripts/merge-branch.sh <branch> [--remove]
#
# Run from the main checkout, on dev, with no tracked changes. Steps:
#   1. rebase <branch> onto dev in its worktree when dev has moved
#      (a conflict aborts the rebase and stops: resolve it in the worktree);
#   2. measure the ty diagnostic count on dev (the baseline to keep);
#   3. git merge --no-ff --no-commit, then npm run api:sync and stage the
#      regenerated openapi.yaml and client (they join the merge commit);
#   4. check.sh --fast, the full backend suite, and the frontend tests when
#      the branch touches lncrawler-frontend/; ty may fail only at or below
#      the baseline count;
#   5. all green: commit the merge. Anything red: git merge --abort.
# --remove then deletes the branch's worktree (scripts/worktree.sh remove).
# Logs: /tmp/merge-<branch>/.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
branch="${1:?usage: scripts/merge-branch.sh <branch> [--remove]}"
remove="${2:-}"
logs="/tmp/merge-${branch//\//-}"
mkdir -p "$logs"
cd "$ROOT"

die() { echo "merge-branch.sh: $*" >&2; exit 1; }
ty_count() { scripts/check.sh --only ty 2>&1 | sed -n 's/^Found \([0-9]*\) diagnostic.*/\1/p' | tail -1; }

[ "$(git rev-parse --abbrev-ref HEAD)" = dev ] || die "not on dev"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "dev has uncommitted changes"
git rev-parse -q --verify "refs/heads/$branch" >/dev/null || die "no branch $branch"

if ! git merge-base --is-ancestor dev "$branch"; then
    wt="$(git worktree list --porcelain | awk -v b="refs/heads/$branch" '/^worktree /{w=substr($0,10)} $0=="branch "b{print w}')"
    [ -n "$wt" ] || die "$branch is behind dev and has no worktree to rebase in"
    echo "== rebase $branch onto dev ($wt)"
    if ! git -C "$wt" rebase -q dev; then
        git -C "$wt" rebase --abort
        die "rebase conflict: resolve it in $wt (git rebase dev), then rerun"
    fi
fi

echo "== ty baseline on dev"
base_ty="$(ty_count)"; base_ty="${base_ty:-0}"
echo "   $base_ty diagnostics"

abort() { echo "merge-branch.sh: $* -- aborting the merge (logs in $logs)" >&2; git merge --abort; exit 1; }

echo "== merge $branch"
git merge --no-ff --no-commit -q "$branch" >"$logs/merge.log" 2>&1 || abort "merge conflict"
(cd lncrawler-frontend && env -u NODE_ENV npm run api:sync) >"$logs/api-sync.log" 2>&1 || abort "api:sync failed"
git add lncrawler-api/openapi.yaml lncrawler-frontend/src/generated

echo "== check.sh --fast"
scripts/check.sh --fast >"$logs/check.log" 2>&1
failed="$(sed -n '/=== Summary/,$p' "$logs/check.log" | awk '$2=="FAIL"{print $1}')"
for step in $failed; do
    if [ "$step" = ty ]; then
        now_ty="$(ty_count)"
        [ "${now_ty:-0}" -le "$base_ty" ] || abort "ty: $now_ty diagnostics, dev has $base_ty"
    else
        abort "check.sh step $step failed"
    fi
done

echo "== backend suite"
scripts/run-api.sh test >"$logs/backend-test.log" 2>&1 || abort "backend suite failed (tail $logs/backend-test.log)"
grep -E "^Ran " "$logs/backend-test.log"

if git diff --cached --quiet HEAD -- lncrawler-frontend; then
    echo "== frontend tests: no frontend change, skipped"
else
    echo "== frontend tests"
    scripts/check.sh --only frontend-test >"$logs/frontend-test.log" 2>&1 || abort "frontend tests failed"
fi

git commit -q --no-edit >"$logs/commit.log" 2>&1 || abort "commit failed (hook output in $logs/commit.log)"
echo "== merged: $(git log --oneline -1)"
if [ "$remove" = --remove ]; then
    scripts/worktree.sh remove "$branch"
fi
