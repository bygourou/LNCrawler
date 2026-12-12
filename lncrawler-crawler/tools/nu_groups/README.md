# NovelUpdates group sweep

Finds the translation groups listed on NovelUpdates that have more than a few series, takes
their real website, checks that the site still answers, and lists the ones the crawler does
not support yet. The output is the input for adding new sources in `sources/` (see
`../../SOURCE_GUIDE.md`).

NovelUpdates protects the group pages with Cloudflare and needs a logged-in session to show
the release links, so the scripts use your own browser session cookies. They are rate limited
on purpose.

## Pipeline

| Step | Script | Login | Reads | Writes |
|---|---|---|---|---|
| 1 (optional) | `crawl_release_feed.py` | no | NovelUpdates homepage feed | `active_groups.json` |
| 2 | `resolve_groups.py` | yes | `cookies.json`, `active_groups.json`, `sources/` | `all_groups.txt`, `group_details.json`, `groups.csv`, `sweep.done` |
| 3 | `check_liveness.py` | no | `groups.csv` | `groups_checked.csv` |
| 4 | `build_candidates.py` | no | `groups_checked.csv`, `sources/` | `candidates.csv` |
| loop | `refresh.sh` | no | | runs steps 3 and 4 every 2 h until `sweep.done` exists |

Step 1 only sets the order: groups with recent releases are resolved first. Step 2 walks the
whole group list (about 8,300 groups), so step 1 is not needed for completeness.

## Setup

Python 3.10 or newer with `curl_cffi`, in a dedicated environment:

```bash
uv venv --allow-existing ~/.cache/nu-groups-venv
uv pip install --python ~/.cache/nu-groups-venv/bin/python curl_cffi
export NU_GROUPS_PYTHON=~/.cache/nu-groups-venv/bin/python
```

Cookies: log in to novelupdates.com in your browser, then export the cookies of
`novelupdates.com` (the `.novelupdates.com` and `www.novelupdates.com` domains) to
`$NU_GROUPS_DIR/cookies.json`, as a JSON list. Each entry needs `name`, `value`, `domain` and
`path`; the other fields are ignored. Make the file private (`chmod 600`). These cookies are
your login: never commit them.

## Running

Run everything from `lncrawler-crawler/`:

```bash
mkdir -p ~/.cache/nu-groups
PY=~/.cache/nu-groups-venv/bin/python

# 1. Optional: the homepage feed, about 75 pages, no login needed
$PY -I tools/nu_groups/crawl_release_feed.py

# 2. The sweep (needs cookies.json). Resumable: rerun it to continue.
nohup $PY -I tools/nu_groups/resolve_groups.py >> ~/.cache/nu-groups/resolve.log 2>&1 &

# 3 + 4. Liveness and candidate list, rebuilt every 2 hours while the sweep runs
NU_GROUPS_PYTHON=$PY nohup tools/nu_groups/refresh.sh > ~/.cache/nu-groups/refresh.log 2>&1 &
```

Watch progress with `tail -f ~/.cache/nu-groups/resolve.log`. Each line is
`<index> <slug> <series> <domain>`.

Things to know:

- **Speed.** NovelUpdates answers 429 above roughly 6 requests a minute. Each group costs one
  request, plus one more when it has more than `NU_MIN_SERIES` series. A full sweep takes
  about a day. The script never runs faster than `NU_DELAY`.
- **Resume.** `group_details.json` is the cache. Groups already in it are skipped, so a
  restart continues where the run stopped. Killing the process is safe.
- **Logged out.** When the page no longer shows a logout link, the sweep stops, keeps its
  cache and does not write `sweep.done`. Export the cookies again and rerun step 2.
- **Done.** `sweep.done` marks a finished sweep. `refresh.sh` then does one last pass and
  exits by itself. If the sweep dies, nothing stops `refresh.sh`: kill it yourself.
- **Terms.** This runs your own account at a throttled pace. Check NovelUpdates' terms before
  running it at a larger scale.

## Output files

All files are in `$NU_GROUPS_DIR` (default `~/.cache/nu-groups`).

`groups.csv`: groups with more than `NU_MIN_SERIES` series, biggest first.

| Column | Meaning |
|---|---|
| `group` | Group name from NovelUpdates |
| `nu_url` | NovelUpdates group page |
| `series` | Number of series the group is credited with |
| `feed_releases` | Releases seen in the homepage feed (step 1), empty if not seen there |
| `last_release` | Date of the most recent release, as NovelUpdates shows it (`MM/DD/YY`) |
| `domain` | Website host: from the first release link, or the group's URL field |
| `already_supported` | `yes` if `domain` appears in a URL in `sources/**/*.py` |
| `url_field` | The URL field from the group page, as is |
| `sample_chapter_url` | Chapter URL the release link redirected to |

`groups_checked.csv`: `groups.csv` plus `http_status`, `final_domain` (after redirects),
`status` (the verdict, below) and `platform` (`yes` for hosting platforms).

`candidates.csv`: one row per domain that is alive, is not a platform, and is not already a
source. Columns: `domain`, `final_domain`, `group`, `series`, `last_release`, `status`,
`sample_chapter_url`, `nu_url`.

Verdicts in `status`: `alive`, `alive (cloudflare)` (the site answered with a challenge page,
its content is not checked), `redirects` (the final host differs from the domain), `parked`,
`dead` (404 or 5xx), `dead (<error>)` (connection failure), `no domain`.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `NU_GROUPS_DIR` | `~/.cache/nu-groups` | all scripts |
| `NU_MIN_SERIES` | `5` | `resolve_groups.py` (the `groups.csv` threshold) |
| `NU_DELAY` | `4` | `resolve_groups.py` (seconds between NovelUpdates requests) |
| `NU_GROUPS_PYTHON` | `python3` | `refresh.sh` (interpreter with `curl_cffi`) |
| `REFRESH_SECONDS` | `7200` | `refresh.sh` |

Scripts are run with `python3 -I`, as the rest of `tools/`: the working directory and
`PYTHON*` variables are not used for imports.

## Known limits

- **Supported domains** are every host that appears in a URL in `sources/**/*.py`, comments
  included. A site mentioned in a comment counts as supported.
- **Feed releases** only cover the homepage feed, about ten days.
- **Liveness** is one request to the site root. A 403 without a Cloudflare page counts as
  `alive`.
- **Redirect resolution** follows at most three NovelUpdates hops. A group with no release
  link keeps the domain from its URL field, when it has one.

## Other group directories

The same pipeline runs on directories other than NovelUpdates. Each crawler writes one
JSON file per directory in `$NU_GROUPS_DIR/<dir>/`, and the builder turns those into
candidate CSVs with the same host rules as `build_candidates.py` (platform subdomains kept
and tagged in `hosted_on`, bare platform roots dropped, domains already in `sources/`
dropped, plus domains already queued in `candidates.csv` or `nf/nf_candidates.csv`).

| Script | Directory | Gives |
|---|---|---|
| `crawl_novel_finder.py sites` | novelfinder.net | group name, series count, website |
| `crawl_multi.py novelindex` | novel-index.com/Teams (FR) | team name, works count, site when the team declares one |
| `crawl_multi.py miraik` | miraik.jimdofree.com (ES) | group name, `[Página]` link, no series count |
| `crawl_multi.py rodovia` | rodoviadasnovels.com.br (PT-BR) | team name, novels count, site from JSON-LD `sameAs` |
| `crawl_multi.py novelreleases` | novelreleases.com/group | team name, series count, site only when the page publishes a domain |
| `crawl_multi.py otakuupdates` | otakuupdates.com/groups | 10,821 groups over 181 pages, `website` field per group, no series count |

Outputs:

- `nf/nf_candidates.csv`: NovelFinder candidates (`domain`, `group`, `series`, `website`,
  `hosted_on`, `manga_hint`, `nf_url`). The NovelFinder directory is crawled with
  `crawl_novel_finder.py directory` (all groups) then `crawl_novel_finder.py sites`
  (one page per group above the series threshold).
- `multi/multi_candidates.csv`: candidates from the other directories with a known count
  and more than five series (`domain`, `group`, `series`, `website`, `hosted_on`,
  `manga_hint`, `source`, `source_url`).
- `multi/multi_candidates_nocount.csv`: same columns, for directories that publish no
  series count (MiraiK and OtakuUpdates today). The count has to be established on the
  group's own site by the counting pass, not by this script.

OtakuUpdates rows are declared-website only: its `website` field often holds a Discord
invite, a Facebook page or a link tree rather than a site, so the builder drops those
(2,608 of 4,713 in the 2026-12-09 crawl). Groups with no `website` are skipped (6,108).

Liveness, novel-versus-manga and the paywall rule stay with the coordinator's triage: these
CSVs are unfiltered on those points.
