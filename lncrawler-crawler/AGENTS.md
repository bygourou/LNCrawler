# lncrawler-crawler

One Python module per site in `sources/<lang>/`, core library in `lncrawl/`.

- Adding or fixing a source: follow `SOURCE_GUIDE.md` (triage, skeleton, `verify` scorecard).
- Not a package: the API imports it through `sys.path` (`lncrawler-api/lncrawler_api/utils/crawler_path.py`).
- Same tooling as the API (ruff, mypy, ty, ast-grep), run from the `lncrawler-api` venv.
- No tests here: crawler behaviour is tested from the API (`lncrawler_api/tests/test_crawler_*`,
  `test_source_*`), see `lncrawler-api/AGENTS.md` to run them.
