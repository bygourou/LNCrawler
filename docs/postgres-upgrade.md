# PostgreSQL major upgrade: 17 → 18

Logical dump/restore into a fresh PostgreSQL 18 cluster, inside a planned
one-day maintenance window. The old PG17 cluster and its volume are left
untouched, which is what makes rollback cheap.

The same procedure applies to prod and to the local dev stack (see
[Local dev](#local-dev-the-short-version) at the end); only the host differs.
Local data is dev data, not a copy of prod — never size prod decisions from it.

## Target version, and why 18 (evidence, checked 2026-12-12)

- PostgreSQL 19.0 was released **2026-11-19**; PG 18.7 and 17.12 on
  2026-11-12. Source: <https://www.postgresql.org/support/versioning/>
  (accessed 2026-12-12).
- Django 6.1 (released **2026-08-05**, i.e. *before* PG 19 existed) documents
  "Django supports PostgreSQL 15 and higher" and requires psycopg 3.1.12+;
  its 6.1 release notes call out PostgreSQL **18+** features (virtual
  `GeneratedField` columns) but never mention 19.
  Sources: <https://docs.djangoproject.com/en/6.1/ref/databases/>,
  <https://docs.djangoproject.com/en/6.1/releases/6.1/> (accessed 2026-12-12).
  This project pins Django 6.1.1 and psycopg 3.3.6 (`lncrawler-api/pyproject.toml`).
- The `postgres` Docker image for 18+ changed layout
  (verified against the live Hub page and a pulled `postgres:18`, 2026-12-12):
  `PGDATA=/var/lib/postgresql/18/docker` (versioned subdir; 19 would be
  `/var/lib/postgresql/19/docker`) and the declared `VOLUME` is now
  `/var/lib/postgresql`. Mounts must target the new location.
  Source: <https://hub.docker.com/_/postgres>.
- PG 18 `initdb` enables data checksums **by default**
  (`--no-data-checksums` opts out). Source: PG 18 release notes,
  <https://www.postgresql.org/docs/18/release-18.html>. Confirmed empirically
  in the rehearsal: a fresh `postgres:18` reports `show data_checksums = on`,
  whereas the current PG17 cluster reports `off`.

**Decision:** target **18** — the latest major with explicit Django 6.1
support evidence. 19 fits the letter of "15 and higher" but postdates
Django 6.1 and is untested by it; do 19 as a later, separate upgrade once a
Django release names it. If that call is ever reversed, the procedure below
is unchanged — only the image tag, the volume name and `PGDATA` subdir move.

## Method: dump/restore, not pg_upgrade

Chosen: `pg_dump -Fc` from PG17, `pg_restore` into a fresh PG18 cluster.

- Fits the one-day window comfortably (see timings below); pg_upgrade's
  advantage is minutes of downtime on very large databases, which we do not
  need and which would have to share one host/volume with both majors.
- Dump/restore produces a clean cluster (checksums on, current collation,
  no bloat carried over) and a portable backup file as a by-product.
- The PG17 data is never opened by PG18, so it stays pristine for rollback.
  With pg_upgrade the old cluster is upgraded in place and rollback means
  restoring a backup.

Revisit pg_upgrade only if the prod database turns out to be tens of GB and
the window shrinks; measure prod first (below), don't guess from local.

## What the rehearsal proved (2026-12-12, local dev data)

Source: the local `lncrawler` database, **51 MB**
(`pg_database_size = 53,769,907` bytes), 59 public tables, extensions
`pg_trgm` 1.6 and `unaccent` 1.1 (plus built-in `plpgsql`), a single
superuser role `postgres` (the compose `POSTGRES_USER`), libc collation
`en_US.utf8`. The server also holds unrelated dev/test databases
(`lncrawler_bench` 3.4 GB, `test_lncrawler*`, …) — only `lncrawler` is the
app database and the only one this procedure touches. Note the compose file
uses a **named volume** (`postgres_data`), not a bind-mounted `./postgres_data`.

Throwaway `postgres:18` (18.7) on an isolated network, dump/restore only,
live stack untouched at every step:

| Step | Time | Notes |
| --- | --- | --- |
| `pg_dump -Fc` | 0.6 s | 2.9 MB dump file |
| `pg_restore --jobs=4 --exit-on-error` | 1.2 s | no errors, no collation/ICU warnings in the log |
| `ANALYZE;` | 0.9 s | explicit, after restore |
| Row-count comparison | — | all **59 tables identical** (`count(*)` per table, old vs new) |
| Django vs PG 18.7 | 1.8–2.3 s each | `migrate --check` exit 0; `check --database default` clean; shell reads returned the same counts (12 novels, 11,600 chapters, 17 jobs) |

Restored size was 22 MB against 51 MB on PG17 (the old cluster carries dev
bloat; index count matched exactly, 257 = 257). At 51 MB these numbers are
dominated by fixed overhead, so per-GB figures are crude upper bounds:
roughly **≤15 s/GB dump, ≤30 s/GB restore, ≤20 s/GB analyze** — budget
**~1 min/GB all-in plus a few minutes fixed cost**, and measure prod's real
size before promising a duration:

```bash
docker exec lncrawler-db-1 psql -U postgres -d postgres \
  -c "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database order by pg_database_size(datname) desc;"
```

(`lncrawler-db-1` is the prod container name when run from the prod compose
project; on the dev box it is the same name by coincidence of project naming.)

## Before the window

- [ ] External backup restore-tested, restore time known (deploy-v3 "Before").
- [ ] Maintenance page tested on/off.
- [ ] This checkout's `docker-compose.yml` deployed / ready to apply:
      `image: postgres:18`, volume `postgres_data_18:/var/lib/postgresql`,
      old `postgres_data` volume still declared. Healthcheck unchanged
      (`pg_isready` is still in the image).
- [ ] Prod DB size measured (command above) and expected duration written
      into the window plan. Extensions inventoried:
      `docker exec lncrawler-db-1 psql -U postgres -d lncrawler -c '\dx'`
      — every extension must exist in the `postgres:18` image (contrib
      extensions such as `pg_trgm`/`unaccent` do).
- [ ] Roles inventoried: `docker exec lncrawler-db-1 psql -U postgres -c '\du'`.
      `pg_dump` does not carry roles. If prod has roles beyond the compose
      superuser, capture them now:
      `docker exec lncrawler-db-1 pg_dumpall -U postgres --globals-only > backups/globals-pre-pg18.sql`
      and replay that file into the fresh cluster before restoring.
- [ ] Disk space for the dump (≈10–30 % of DB size in `-Fc`) plus a second
      copy kept off-box.

## Window procedure

Record timings and outputs at every step.

### 1. Maintenance on, stop the writers

```bash
touch nginx-proxy/maintenance.on
docker compose stop -t 40 crawler scheduler api
```

Good: no writer touches the DB from here on. Read-only one-off
`docker compose run --rm api` commands are still allowed (step 2 of
deploy-v3 uses the same pattern).

### 2. Snapshot row counts (before anything changes)

The old database will be stopped later, so capture the reference counts now,
in one file to diff against after the restore:

```bash
mkdir -p backups
{ for t in $(docker exec lncrawler-db-1 psql -U postgres -d lncrawler -Atc \
    "select tablename from pg_tables where schemaname='public' order by tablename;"); do
    printf '%s ' "$t"
    docker exec lncrawler-db-1 psql -U postgres -d lncrawler -Atc "select count(*) from public.\"$t\";"
  done; } > backups/counts-pre-pg18.txt
wc -l backups/counts-pre-pg18.txt   # expect one line per public table (59 locally)
```

### 3. Dump

```bash
time docker exec lncrawler-db-1 pg_dump -U postgres -d lncrawler -Fc \
  > backups/pre-pg18-$(date +%F-%H%M).dump
ls -lh backups/pre-pg18-*.dump
```

Verify the file is a readable custom-format dump before going further:

```bash
docker cp backups/pre-pg18-<ts>.dump lncrawler-db-1:/tmp/pre-pg18.dump
docker exec lncrawler-db-1 pg_restore --list /tmp/pre-pg18.dump | head
```

Good: the table of contents lists the schema. Copy the dump off-box too.

### 4. Stop the old database, switch to PG18

```bash
docker compose stop db
docker volume ls | grep postgres_data   # postgres_data (PG17) must still exist
docker compose up -d db                  # starts postgres:18 on the NEW empty volume
```

Good: a fresh, empty PG18 cluster. Two traps:

- Do **not** point the 18 image at the old `postgres_data` volume: its
  `PGDATA` is now `/var/lib/postgresql/18/docker`, so the PG17 files under
  `data/` would be ignored and initdb would silently create an empty
  cluster in the versioned subdir. The new volume name prevents this.
- Do **not** delete `postgres_data` — it is the rollback target.

Verify the fresh cluster:

```bash
docker exec lncrawler-db-1 psql -U postgres -d lncrawler -Atc "show data_checksums;"  # expect: on
docker exec lncrawler-db-1 postgres --version                                          # PostgreSQL 18.x
```

If extra roles were captured in "Before", replay `backups/globals-pre-pg18.sql`
now (`psql -U postgres -d postgres -f …` inside the container), before restore.

### 5. Restore

```bash
docker cp backups/pre-pg18-<ts>.dump lncrawler-db-1:/tmp/pre-pg18.dump
time docker exec lncrawler-db-1 pg_restore -U postgres -d lncrawler \
  --jobs=4 --exit-on-error /tmp/pre-pg18.dump
```

Good: exit 0, no errors. Any error → stop here, keep the maintenance page
on, and roll back (below) rather than debugging against a half-restored DB
with the app up. Then analyze:

```bash
time docker exec lncrawler-db-1 psql -U postgres -d lncrawler -c 'ANALYZE;'
```

### 6. Verify (all must pass before the app starts)

```bash
# 6a. Exact row counts, new cluster vs the step-2 snapshot: must be empty diff.
{ for t in $(docker exec lncrawler-db-1 psql -U postgres -d lncrawler -Atc \
    "select tablename from pg_tables where schemaname='public' order by tablename;"); do
    printf '%s ' "$t"
    docker exec lncrawler-db-1 psql -U postgres -d lncrawler -Atc "select count(*) from public.\"$t\";"
  done; } > backups/counts-post-pg18.txt
diff -u backups/counts-pre-pg18.txt backups/counts-post-pg18.txt   # expect: no output

# 6b. Extensions present at the expected versions.
docker exec lncrawler-db-1 psql -U postgres -d lncrawler -c '\dx'

# 6c. Django agrees the schema is current and healthy.
docker compose run --rm --no-deps api python manage.py migrate --check
docker compose run --rm --no-deps api python manage.py check --database default
docker compose run --rm --no-deps api python manage.py shell -c "
from django.db import connection
with connection.cursor() as c:
    c.execute('select count(*) from lncrawler_api_novel'); print('novels', c.fetchone()[0])
    c.execute('select count(*) from lncrawler_api_chapter'); print('chapters', c.fetchone()[0])
"
```

Good: empty diff, extensions `pg_trgm`/`unaccent` present, both Django
commands exit 0, counts match the snapshot. No invalid indexes:
`SELECT indexrelid::regclass FROM pg_index WHERE NOT indisvalid;` returns nothing.

### 7. Start the app, maintenance off

```bash
docker compose up -d --no-deps api        # smoke test as in deploy-v3 step 4
docker compose up -d --no-deps crawler scheduler
rm nginx-proxy/maintenance.on
```

From here on, this is a one-way door for cheap rollback (see below): writes
now land in PG18 only.

## Rollback

Only valid **before** step 7 lets writes through. The old cluster was never
modified, so rollback is: put the old image and old volume back.

1. `docker compose stop crawler scheduler api db`
2. In `docker-compose.yml`: `image: postgres:17` and volume
   `postgres_data:/var/lib/postgresql/data` (the pre-upgrade values).
3. `docker compose up -d db` — PG17 reopens `postgres_data` exactly as left.
4. Verify: `select version();` shows 17.x; rerun the step-2 count query and
   diff against `backups/counts-pre-pg18.txt` (expect identical).
5. `docker compose up -d --no-deps api crawler scheduler`, then
   `rm nginx-proxy/maintenance.on`.

After PG18 has accepted writes, rollback instead means: dump PG18 and
restore that dump into PG17 (same commands, majors swapped), or fall back
to the external backup. **Never** delete `postgres_data` (PG17) or
`postgres_data_18` until the new cluster has survived normal operation —
and keep the `pre-pg18-*.dump` file with the backups.

## Local dev (the short version)

Identical steps on the dev box, in the main repo checkout (not a worktree),
with the usual warning that local data is dev data. The dev stack is shared
— other agents may be running tests against `lncrawler-db-1` — so:

- Rehearse first with throwaway containers exactly as in the 2026-12-12
  rehearsal (dump the running DB read-only, restore into a `postgres:18`
  container on its own network/port, compare counts, point a one-off
  `lncrawler-api` container at it) **before** touching the dev volume.
- Only then run the window procedure against the dev compose project, in a
  quiet moment, and expect `test_lncrawler*` databases to be recreated by
  the next test run (they are not part of the app DB and are not dumped).
- On this box `backups/` is root-owned (earlier dumps were written as
  root), so the counts/dump redirects above fail with permission denied.
  Write them to `/tmp` first, then copy them into `backups/` with a
  throwaway root container, e.g. `docker run --rm
  -v "$PWD/backups:/out" -v /tmp/counts-17.txt:/counts.txt:ro postgres:18
  cp /counts.txt /out/counts-pre-pg18.txt`.
- Rollback is the same reply of old image + old volume.

## Compose settings carried over unchanged

The service `command:` tuning (`shared_buffers=384MB`,
`effective_cache_size=1GB`, `maintenance_work_mem=128MB`,
`autovacuum_work_mem=64MB`, `work_mem=8MB`, `max_connections=40`,
`max_parallel_workers_per_gather=0`, `jit=off`) and the 1536m limits apply
to PG18 unchanged; the healthcheck (`pg_isready -U ${POSTGRES_USER}`) is
still valid in the 18 image.

Two diagnostic settings were added later and apply unchanged to any
future major-version upgrade: `shared_preload_libraries=pg_stat_statements`
and `log_min_duration_statement=500ms`, plus a 10 MB × 3 cap on the
container log. See [Postgres statement statistics](pg-stat-statements.md).
