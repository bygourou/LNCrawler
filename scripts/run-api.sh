#!/usr/bin/env bash
# Run manage.py on THIS checkout's code (main checkout or a worktree), in a
# throwaway container from the lncrawler-api image: same env and network as
# lncrawler-api-1, but this checkout's lncrawler-api/ and lncrawler-crawler/
# mounted, and your uid (no root-owned __pycache__ left behind). Logs go to
# the container's /tmp and media/ is an empty tmpfs: tests never write into
# the dev media files.
#
#   scripts/run-api.sh test                       full suite (both apps, --parallel 4 --keepdb)
#   scripts/run-api.sh test lncrawler_api -k foo  subset (test runs always get --noinput --keepdb)
#   scripts/run-api.sh -e DEBUG=False check --deploy
#
# `test` runs get their own database per checkout (lncrawler_<dir name>), so
# several worktrees can run the suite at the same time. Other commands use the
# dev database. Needs the lncrawler-api-1 container running (for its env).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER="lncrawler-api-1"

extra=()
while [ "${1:-}" = "-e" ]; do
    extra+=(-e "$2")
    shift 2
done
[ $# -gt 0 ] || { sed -n '2,16p' "$0" >&2; exit 2; }

if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true; then
    echo "run-api.sh: $CONTAINER is not running (docker compose up -d)" >&2
    exit 3
fi

env_args=()
while IFS= read -r line; do
    case "$line" in PATH=* | HOSTNAME=* | HOME=* | "") ;; *) env_args+=(-e "$line") ;; esac
done < <(docker inspect "$CONTAINER" --format '{{range .Config.Env}}{{println .}}{{end}}')

if [ "$1" = "test" ]; then
    name="$(basename "$ROOT" | tr -c 'a-zA-Z0-9\n' '_' | tr 'A-Z' 'a-z')"
    env_args+=(-e "POSTGRES_DB=lncrawler_$name")
    if [ $# -eq 1 ]; then
        set -- test lncrawler_api auth_app --parallel 4
    fi
    # Never prompt, and reuse the test DB (see lncrawler-api/AGENTS.md to reset it).
    case " $* " in *" --noinput "*) ;; *) set -- "$@" --noinput ;; esac
    case " $* " in *" --keepdb "*) ;; *) set -- "$@" --keepdb ;; esac
fi

exec docker run --rm --network lncrawler_default \
    --user "$(id -u):$(id -g)" -e HOME=/tmp -e LOGS_DIR=/tmp/logs -e PYTHONDONTWRITEBYTECODE=1 \
    --mount type=tmpfs,destination=/app/lncrawler-api/media,tmpfs-mode=1777 \
    "${env_args[@]}" -e LOG_LEVEL=WARNING "${extra[@]}" \
    -v "$ROOT/lncrawler-api:/app/lncrawler-api" \
    -v "$ROOT/lncrawler-crawler:/app/lncrawler-crawler" \
    -w /app/lncrawler-api lncrawler-api python manage.py "$@"
