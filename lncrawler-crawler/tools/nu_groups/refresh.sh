#!/usr/bin/env bash
# Rebuild the liveness check and the candidate list every REFRESH_SECONDS (default 7200),
# until resolve_groups.py finishes its sweep (it writes $NU_GROUPS_DIR/sweep.done).
# One last pass runs after the sweep is done.
#
# Environment: NU_GROUPS_DIR (default ~/.cache/nu-groups), NU_GROUPS_PYTHON (the python
# with curl_cffi, default python3), REFRESH_SECONDS.
#
# Run from lncrawler-crawler/ in the background:
#   nohup tools/nu_groups/refresh.sh > ~/.cache/nu-groups/refresh.log 2>&1 &
# If the sweep dies, nothing stops this loop: kill it yourself.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${NU_GROUPS_DIR:-$HOME/.cache/nu-groups}"
PY="${NU_GROUPS_PYTHON:-python3}"
INTERVAL="${REFRESH_SECONDS:-7200}"

while true; do
    date
    "$PY" -I "$HERE/check_liveness.py" || echo "check_liveness.py failed"
    "$PY" -I "$HERE/build_candidates.py" || echo "build_candidates.py failed"
    if [ -e "$OUT/sweep.done" ]; then
        echo "sweep finished, exiting"
        break
    fi
    sleep "$INTERVAL"
done
