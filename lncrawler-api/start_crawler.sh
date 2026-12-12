#!/bin/bash
set -e

. "$(dirname "$0")/wait_for_db.sh"
wait_for_db

echo "Waiting for the api service to apply migrations..."
until python manage.py migrate --check >/dev/null 2>&1; do
  sleep 2
done

echo "Starting crawler supervisor..."
export SERVICE_NAME=crawler
# Lightweight supervisor that keeps CRAWLER_CONCURRENCY warm workers running; each
# claims and runs jobs in its own process, and is replaced after 50 jobs or when its
# RSS outgrows its share of the container's memory (item 3.14).
exec python crawler_supervisor.py
