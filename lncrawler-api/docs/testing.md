# API test checklist

What reviews ask for most often, in order of frequency. Check every item before handing a branch
over; a reviewer will check them anyway.

## 1. Pin the whole response, as literals
- Compare the **whole body** of an error: `{"detail": ..., "code": ..., "errors": {...}}`, never
  only `["errors"]` or the status. A changed `detail` must break a test.
- Expected values are **written in the test**. Never compute them with the code under test, a
  second implementation or a helper that shares its logic (an oracle that changes with the code
  proves nothing).
- Snapshots pin values, not only the shape: a field set to `None`, a list of the wrong length or a
  swapped field (`created_at` ← `updated_at`) must fail.

## 2. Test the success path of every rule, not only its errors
- Normalisation that succeeds needs its own test: trimming (`" unfiled "` behaves like
  `"unfiled"`), case folding, blank meaning "default".
- Defaults are pinned explicitly, both when the parameter is absent and when it is blank.

## 3. Cover the usual edge inputs
For each text or number input (query parameter or body field):
blank, whitespace only, `\x00`, a lone surrogate, over the length cap (1000 characters), a repeated
query parameter (last value wins), and, for JSON bodies, `null`, a list, a string and malformed JSON.
For each route: a doubly invalid request (which keys are reported, which message is `detail`), and
an invalid parameter on a missing or forbidden object (400 comes before 404/403).

## 4. Prove the test can fail
Break the line the test protects (the message, the default, the `strip()`, the bound), run the
test, see it fail, restore. Say in the report which mutations you ran.

## 5. No flaky ordering or timing
- `order_by` a deterministic key; a UUID primary key is random. Give fixtures distinct timestamps
  when the code orders by date.
- No `sleep` or "wait until a thread logs": the suite runs on a loaded machine
  (`test_job_lease`, `test_crawler_supervisor` are known offenders).

## 6. Shape of the test code
- API behaviour is tested over HTTP (`self.client`); pure helpers get unit tests.
- Matrices are `subTest` tables, one row = input + full expected outcome.
- List endpoints pin their query count with a literal.
- Tests are typed like the rest of the code (mypy and ty run on them): annotate helpers,
  `Generator[...]` for `@contextmanager`.
- Tests never write outside temporary storage (`scripts/run-api.sh` mounts an empty `media/`).

## 7. The commit body matches the tests
Every behaviour change the commit message claims has a test, and "before" means current `dev`,
not an intermediate branch.
