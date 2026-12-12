# Deploy crawler v3
Crawler v3 update in prod. Window: 1–2 h.
Keep notes: record timings and outputs at every step.

## Before
- External backup restore-tested; know the restore time.
- Maintenance page tested on (503) and off (normal).
- Pre-window migration in prod; no invalid indexes:
  `SELECT indexrelid::regclass FROM pg_index WHERE NOT indisvalid;`
- Rehearsal done in <2 h; rollback proven.
- Postgres 17. (Upgrading the Postgres major itself — 17 → 18, dump/restore
  in a maintenance window — is a separate procedure: [postgres-upgrade.md](postgres-upgrade.md).)
- Build api image, note image id + commit, pick smoke source (no user data, not canonical) and copy its folder before smoke test: `docker compose build api && docker image ls lncrawler-api && git checkout <v3 commit>`

## Window
### 1. Maintenance on, stop workers
```bash
touch nginx-proxy/maintenance.on
docker compose stop -t 40 crawler scheduler
```
Good: workers stopped. Note: drained jobs requeue ≤300 s after reopening — normal. Copy smoke-source folder here if not done.
### 2. Migrate
```bash
docker compose run --rm --no-deps api python manage.py migrate
```
Good: exit 0. Stop: 5 lock failures → rollback.
### 3. Backfill
```bash
docker compose run --rm --no-deps api python manage.py v3_window_backfill
```
Good: run twice; 2nd run changes nothing.
### 4. Api up, smoke test
```bash
docker compose up -d --no-deps api   # up, not start
```
Smoke: loose chapter reads; cold 7z reads; crawl v2 source (crawler up, folder copied first) imports as v3; epub job opens. Any fail → rollback.
### 5. Prune report-only, start workers
Set `.env` `LNCRAWL_PRUNE_APPLY=0` BEFORE recreate (unset default is apply):
```bash
docker compose up -d --no-deps --force-recreate crawler scheduler
docker exec lncrawler-scheduler-1 printenv LNCRAWL_PRUNE_APPLY
```
Good: `printenv` prints `0`.
### 6. Maintenance off
```bash
rm nginx-proxy/maintenance.on
```
Site live. No cheap rollback after this.

## Rollback (before step 6 only)
1. Migrate back on v3 checkout: `docker compose run --rm --no-deps api python manage.py migrate lncrawler_api 0137_v3_window_chapter_pos_swap`
2. `git checkout v3-prewindow`
3. `docker compose up -d --force-recreate`
4. Restore smoke folder copy + smoke rows children-first; never `TRUNCATE`.
5. Remove the `LNCRAWL_PRUNE_APPLY` line from `.env`.
Half-applied (`already exists`): check `sqlmigrate` vs `\d <table>`; fake only if all statements present.
Invalid index: `DROP INDEX CONCURRENTLY <index>;` then migrate again.
After step 6: external backup only.

## After
- Fingerprints count→0 automatic (scheduler task, days): `SELECT count(*) FROM lncrawler_api_novelfromsource WHERE fingerprinted_at IS NULL;`
- Queue moves, run twice hours apart: `SELECT status, count(*) FROM lncrawler_api_job GROUP BY status ORDER BY status;`
- Report week: verify env=0; snapshot `purge_decisions.json`; spot-check deletes (right case/sibling/coverage ≥0.95/comment losses OK); then env=1 + recreate scheduler.
- Verify sweep: `enqueue_verify_sweep --dry-run`, read, then `enqueue_verify_sweep`; one MTL decision line per flagged source in `mtl-review.md`.
- Metrics: `memory.peak` ≤ `memory.max`; worker exits mostly "jobs".

## Troubleshooting
- Stuck `searching` job: known — leave it.
- Jobs reappear after restart: normal lease expiry/requeue.
- Site stuck 503: flag file left — `rm nginx-proxy/maintenance.on`.
- Logs: `docker logs <container>`.

Later commit deletes `lncrawl/legacy_v2/` when 0 enabled sources lack `build_record`.
