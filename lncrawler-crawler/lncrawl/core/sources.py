"""Source discovery and registry.

Walks the sibling `sources/` directory, imports every crawler module and
registers its `Crawler` subclasses by hostname. Sources are plain Python files
(the same authoring model as lightnovel-crawler) placed under
`sources/<lang>/...`.
"""

import ast
import datetime
import importlib.util
import json
import logging
import os
import re
import sys
from collections.abc import Iterable, Iterator
from hashlib import md5
from types import ModuleType
from typing import cast
from urllib.parse import urlparse

from lncrawl.constants import SOURCES_DIR
from lncrawl.core.crawler import DISABLE_KINDS, Crawler
from lncrawl.core.keys import normalize_source_name, source_key

logger = logging.getLogger(__name__)

crawler_list: list[type[Crawler]] = []
crawler_map: dict[str, type[Crawler]] = {}
_loaded = False

# Lazy source index: host -> source file. Built from a static AST scan of the
# source files so a download imports only the one file it needs instead of the
# whole `sources/` tree (~170 files, tens of MB of modules).
_index_hosts: dict[str, str] = {}
_index_built = False
_loaded_files: set[str] = set()

# Disabled sites: `sources/disabled.yaml` carries one row per site that
# must not be crawled, replacing the stub `.py` files (`is_disabled = True`). The file is
# parsed by `load_disabled` below; there is no PyYAML in the crawler image and the format
# needs none (see the file's header for the subset that is accepted).
DISABLED_PATH = os.path.join(SOURCES_DIR, "disabled.yaml")
_DISABLED_KEYS = frozenset(
    ("domain", "hosts", "reason", "disable_reason", "date", "tested")
)
_DATE_SHAPE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class DisabledRegistryError(ValueError):
    """`sources/disabled.yaml` (or its clash with a live crawler) is not usable."""


class DisabledEntry:
    """One `disabled.yaml` row: a site that exists as data, not as a crawler.

    ``domain`` is the site's identity — the normalized host of the deleted stub's first
    `base_url`, i.e. the `key` that stub's crawler derived — and ``hosts`` the other
    normalized hosts it answered to. ``reason`` is the `disable_kind` enum value and
    ``disable_reason`` the free text the stub carried next to it.
    """

    __slots__ = ("date", "disable_reason", "domain", "hosts", "reason", "tested")

    def __init__(
        self,
        domain: str,
        reason: str,
        disable_reason: str | None = None,
        hosts: Iterable[str] = (),
        date: str | None = None,
        tested: str | None = None,
    ) -> None:
        self.domain = domain
        self.reason = reason
        self.disable_reason = disable_reason
        self.hosts = tuple(hosts)
        self.date = date
        self.tested = tested

    @property
    def handles(self) -> tuple[str, ...]:
        """Every normalized name this row answers to: its identity, then its alias hosts."""
        return (self.domain,) + self.hosts

    def __eq__(self, other: object) -> bool:
        return isinstance(other, DisabledEntry) and all(
            getattr(self, field) == getattr(other, field) for field in self.__slots__
        )

    def __repr__(self) -> str:
        return f"DisabledEntry(domain={self.domain!r}, reason={self.reason!r})"


# The parsed `disabled.yaml`: `disabled_list` in file order, `disabled_map` from every
# handle (domain and alias hosts, normalized) to its row.
disabled_list: list[DisabledEntry] = []
disabled_map: dict[str, DisabledEntry] = {}
_disabled_loaded = False


def _register_keys(url: str) -> Iterable[str]:
    """Every host/lookup key `_register` maps for one normalized base URL."""
    yield url
    yield url.replace("https://", "http://")
    yield url.replace("http://", "https://")
    host = urlparse(url).hostname
    if host:
        yield host
        if host.startswith("www."):
            yield host[4:]
        else:
            yield "www." + host


def _register(cls: type[Crawler]) -> None:
    base_urls = cls.base_url
    if isinstance(base_urls, str):
        base_urls = [base_urls]
    normalized = []
    for url in base_urls:
        url = str(url).strip().lower().rstrip("/")
        if not url:
            continue
        normalized.append(url)
        for key in _register_keys(url):
            crawler_map[key] = cls
    cls.base_url = normalized
    if normalized and not getattr(cls, "source_name", ""):
        cls.source_name = urlparse(normalized[0]).netloc
    # Derived, never a per-class literal. `cls.__dict__` on purpose: a subclass on
    # another domain must get its own key, not inherit its parent's. The flip side is real
    # too — a `key` written on a parent class is *not* inherited by a subclass in another
    # file/site, so a same-site subclass has to repeat it.
    if normalized and not cls.__dict__.get("key"):
        cls.key = source_key(normalized[0])
    # One entry per source file. A lazy single-file load and the full walk in one process
    # must not both append the same class (`load_sources` clears `_loaded_files` for that,
    # so this is a safety net); a duplicate would double the registry the lint reads.
    marker = (getattr(cls, "file_path", None), cls.__name__)
    for index, existing in enumerate(crawler_list):
        if (getattr(existing, "file_path", None), existing.__name__) == marker:
            logger.warning(
                "Source %s (%s) registered twice; keeping the last one",
                marker[1],
                marker[0],
            )
            crawler_list[index] = cls
            return
    crawler_list.append(cls)


def _import_module_from_path(path: str) -> ModuleType | None:
    name = "lncrawl_source_" + md5(path.encode()).hexdigest()  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _language_from_path(path: str) -> str | None:
    rel = os.path.relpath(path, SOURCES_DIR)
    parts = rel.split(os.sep)
    if len(parts) >= 2:
        candidate = parts[0]
        if len(candidate) == 2 and candidate.isalpha():
            # `jp` is the upstream directory name; the ISO code is `ja`.
            return {"jp": "ja"}.get(candidate, candidate)
    return None


def _apply_module(path: str, module: ModuleType) -> list[type[Crawler]]:
    """Set language/file_path and register every Crawler subclass in a module.

    Shared by full discovery and lazy single-file loading so both produce
    identical registry state (host aliases and auto ``source_name``).
    """
    language = _language_from_path(path)
    found: list[type[Crawler]] = []
    for value in vars(module).values():
        if (
            isinstance(value, type)
            and issubclass(value, Crawler)
            and value is not Crawler
            and value.__module__ == module.__name__
            # A mixin sharing a module with its crawler (e.g. XenForoMixinSB in
            # spacebattles.py) is a Crawler subclass by inheritance but defines
            # no base_url of its own: it is a helper for the real crawler below.
            and hasattr(value, "base_url")
        ):
            if language and not value.language:
                value.language = language
            value.file_path = path
            _register(value)
            found.append(value)
    return found


def load_sources(force: bool = False) -> list[type[Crawler]]:
    global _loaded
    if _loaded and not force:
        return crawler_list

    crawler_list.clear()
    crawler_map.clear()
    # A source already imported by the lazy single-file path must not be registered twice:
    # without this, the walk re-imports its file and the registry loses an entry (the lazy
    # class is replaced, and its `crawler_map` hosts point at it), which the lazy path then
    # keeps serving. See `tests/test_source_keys.py`'s lazy-then-full test.
    _loaded_files.clear()

    # A disabled row must never coexist with a crawler for the same host:
    # loading the registry validates the YAML and the collision, so a bad `disabled.yaml`
    # fails loudly here instead of silently shadowing a live source.
    load_disabled(force=True)

    for root, _dirs, files in os.walk(SOURCES_DIR):
        if "__pycache__" in root:
            continue
        for file in files:
            if not file.endswith(".py") or file.startswith("_"):
                continue
            _load_source_file(os.path.join(root, file))

    collisions = disabled_collisions(disabled_list, crawler_list)
    if collisions:
        raise DisabledRegistryError(
            "sources/disabled.yaml hosts also served by a crawler: "
            + "; ".join(collisions)
        )

    _loaded = True
    logger.info(
        "Loaded %d source(s), %d disabled site(s)",
        len(crawler_list),
        len(disabled_list),
    )
    return crawler_list


def _disabled_value(token: str, where: str) -> str | list[str] | None:
    """One value of the `disabled.yaml` subset: `null`, a double-quoted string, or a
    flow list of double-quoted strings. Quoted values are JSON strings, which is also
    valid YAML; anything else (a bare word, a trailing `# comment`, a single-quoted
    string) is rejected rather than half-parsed — silently keeping the comment in a
    host, or accepting `none` as tested-how text, would look valid and never match."""
    token = token.strip()
    if token in ("", "null", "~", "Null", "NULL"):
        return None
    if token.startswith(('"', "[")):
        try:
            value = json.loads(token)
        except json.JSONDecodeError as exc:
            raise DisabledRegistryError(
                f"{where}: {token!r} is not a valid value ({exc})"
            )
        if isinstance(value, str) or (
            isinstance(value, list) and all(isinstance(item, str) for item in value)
        ):
            return value
        raise DisabledRegistryError(
            f"{where}: {token!r} must be a string or a list of strings"
        )
    raise DisabledRegistryError(
        f"{where}: {token!r} must be double-quoted, a flow list, or null "
        f"(bare values are not accepted; quote the value, and put the comment on its own line)"
    )


def _check_normalized_host(value: object, where: str) -> str:
    """A `disabled.yaml` host must already be in normalized form: exactly what
    `normalize_source_name` makes of its URL host — no scheme, no `www.`, lowercase.
    (A hyphen becomes a space under that normalization, as in `keys.lock`, so a space
    inside is normal form, not a defect.) A row that needs normalizing is a row that
    would never match the registry."""
    if not isinstance(value, str) or not value:
        raise DisabledRegistryError(
            f"{where}: host must be a non-empty string, got {value!r}"
        )
    if value != normalize_source_name(value) or "://" in value or "/" in value:
        raise DisabledRegistryError(
            f"{where}: {value!r} is not a normalized host "
            f"(normalized: {normalize_source_name(value)!r})"
        )
    return value


def parse_disabled_text(text: str, where: str = DISABLED_PATH) -> list[DisabledEntry]:
    """Parse and validate `disabled.yaml` content.

    The accepted subset is the whole format: a list of flat rows,

        - domain: "example.com"
          hosts: ["www-alias.example"]
          reason: "blocked"
          disable_reason: "..."
          date: null
          tested: null

    with `#` comment lines and blank lines ignored. `date` is `YYYY-MM-DD` or null and
    `tested` free text or null (both must be filled for a newly disabled site; rows
    migrated from stubs carry null because nobody recorded them — see the file header).
    Raises `DisabledRegistryError` on an unknown key or reason, a missing or
    non-normalized host, a duplicate host, or a duplicate key in a row.
    """
    rows: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    for lineno, raw in enumerate(str(text).lstrip("\ufeff").splitlines(), start=1):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line.startswith("\t"):
            raise DisabledRegistryError(f"{where}:{lineno}: a tab may not indent a row")
        if stripped.startswith("- ") or stripped == "-":
            current = {}
            entry_line = stripped[1:].strip()
            rows.append(current)
            if not entry_line:
                continue
            stripped = entry_line
        elif current is None:
            raise DisabledRegistryError(f"{where}:{lineno}: {raw!r} is outside any row")
        key, sep, token = stripped.partition(":")
        key = key.strip()
        if not sep or key not in _DISABLED_KEYS:
            raise DisabledRegistryError(
                f"{where}:{lineno}: expected one of {sorted(_DISABLED_KEYS)}, got {raw!r}"
            )
        if key in current:
            raise DisabledRegistryError(
                f"{where}:{lineno}: key {key!r} twice in one row"
            )
        current[key] = _disabled_value(token, f"{where}:{lineno} {key}")

    entries: list[DisabledEntry] = []
    claimed: dict[str, DisabledEntry] = {}
    for index, row in enumerate(rows, start=1):
        label = f"{where} row {index} ({row.get('domain')!r})"
        domain = row.get("domain")
        if domain is None:
            raise DisabledRegistryError(f"{label}: no domain")
        domain_str = _check_normalized_host(domain, label)
        reason = row.get("reason")
        if reason is None:
            raise DisabledRegistryError(f"{label}: no reason (one of {DISABLE_KINDS})")
        if reason not in DISABLE_KINDS:
            raise DisabledRegistryError(
                f"{label}: reason {reason!r} is not one of {DISABLE_KINDS}"
            )
        assert isinstance(reason, str)  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        reason_str = reason
        disable_reason = row.get("disable_reason")
        if disable_reason is not None and (
            not isinstance(disable_reason, str) or not disable_reason
        ):
            raise DisabledRegistryError(f"{label}: disable_reason must be text or null")
        hosts = row.get("hosts") or []
        if not isinstance(hosts, list):
            raise DisabledRegistryError(f"{label}: hosts must be a list")
        for host in hosts:
            _check_normalized_host(host, label)
        if len(set(hosts)) != len(hosts):
            raise DisabledRegistryError(f"{label}: hosts lists a host twice")
        if domain in hosts:
            raise DisabledRegistryError(f"{label}: hosts repeats its own domain")
        date = row.get("date")
        if date is not None:
            if not isinstance(date, str) or not _DATE_SHAPE.match(date):
                raise DisabledRegistryError(
                    f"{label}: date {date!r} is not YYYY-MM-DD or null"
                )
            try:
                datetime.date.fromisoformat(date)
            except ValueError:
                raise DisabledRegistryError(
                    f"{label}: date {date!r} is not a real date"
                )
        tested = row.get("tested")
        if tested is not None and (not isinstance(tested, str) or not tested):
            raise DisabledRegistryError(f"{label}: tested must be text or null")
        entry = DisabledEntry(
            domain_str,
            reason_str,
            disable_reason,
            tuple(cast(list[str], hosts)),
            date,
            tested,
        )
        for handle in entry.handles:
            if handle in claimed:
                raise DisabledRegistryError(
                    f"{label}: host {handle!r} is already disabled by {claimed[handle].domain!r}"
                )
            claimed[handle] = entry
        entries.append(entry)
    return entries


def load_disabled(path: str | None = None, force: bool = False) -> list[DisabledEntry]:
    """Read `sources/disabled.yaml` (a missing file is an empty registry, for a checkout
    that predates it). Validated by `parse_disabled_text`; populates `disabled_list` and
    `disabled_map`. The default path is cached; pass `force` or an explicit path to reread.
    """
    global _disabled_loaded
    target = path or DISABLED_PATH
    if _disabled_loaded and not force and target == DISABLED_PATH:
        return disabled_list
    try:
        with open(target, "r", encoding="utf-8-sig") as fp:
            text = fp.read()
    except FileNotFoundError:
        entries: list[DisabledEntry] = []
    else:
        entries = parse_disabled_text(text, target)
    if target == DISABLED_PATH:
        disabled_list[:] = entries
        disabled_map.clear()
        for entry in entries:
            for handle in entry.handles:
                disabled_map[handle] = entry
        _disabled_loaded = True
    return entries


def disabled_collisions(
    entries: Iterable[DisabledEntry], crawlers: Iterable[type[Crawler]]
) -> list[str]:
    """`disabled.yaml` handles that a crawler also claims: a host cannot be both.

    A crawler claims its `key`, its `source_name` and every `base_url` host — the handles
    `source_registry` resolves rows by — so a row colliding with any of them is reported
    (the registry lint and `load_sources` share this one check).
    """
    claimed: dict[str, str] = {}
    for cls in crawlers:
        names = [getattr(cls, "key", ""), getattr(cls, "source_name", "")]
        base_urls = getattr(cls, "base_url", []) or []
        if isinstance(base_urls, str):
            base_urls = [base_urls]
        for url in base_urls:
            names.append(urlparse(str(url)).hostname or "")
        for name in names:
            normalized = normalize_source_name(name)
            if normalized:
                claimed.setdefault(
                    normalized, getattr(cls, "file_path", None) or cls.__name__
                )
    collisions: list[str] = []
    for entry in entries:
        for handle in entry.handles:
            owner = claimed.get(handle)
            if owner is not None:
                collisions.append(
                    f"{handle!r} (disabled.yaml row {entry.domain!r}) is served by {owner}"
                )
    return collisions


def get_disabled_entry(host_or_url: str) -> DisabledEntry | None:
    """The `disabled.yaml` row covering a host or URL, or None.

    Exact after normalization first (`www.` stripped), then a parent host, as `_lookup`
    does for crawlers: `m.example.com` is covered by a row for `example.com`.
    """
    if not host_or_url:
        return None
    host = urlparse(host_or_url).hostname or str(host_or_url).split("/", 1)[0]
    host = normalize_source_name(host)
    if not host:
        return None
    load_disabled()
    entry = disabled_map.get(host)
    if entry is not None:
        return entry
    labels = host.split(".")
    for cut in range(1, len(labels)):
        entry = disabled_map.get(".".join(labels[cut:]))
        if entry is not None:
            return entry
    return None


def get_search_crawlers() -> list[type[Crawler]]:
    load_sources()
    return [
        cls
        for cls in crawler_list
        if cls.search_novel is not Crawler.search_novel
        and not cls.is_disabled
        and not cls.disable_reason
    ]


def get_browse_crawlers() -> list[type[Crawler]]:
    """Sources that can list novels from a browse/all-novels/ranking section."""
    load_sources()
    return [
        cls
        for cls in crawler_list
        if cls.browse_novels is not Crawler.browse_novels
        and not cls.is_disabled
        and not cls.disable_reason
    ]


def _iter_source_files() -> Iterator[str]:
    for root, _dirs, files in os.walk(SOURCES_DIR):
        if "__pycache__" in root:
            continue
        for file in files:
            if file.endswith(".py") and not file.startswith("_"):
                yield os.path.join(root, file)


def _literal_strings(
    node: ast.expr, constants: dict[str, str] | None = None
) -> list[str]:
    """The literal strings an expression yields, resolving the file's own string constants.

    ``[SITE + "/"]`` is as usable for the host index as ``["https://site.com/"]``: what the
    scan must never do is import the file to find out.
    """
    constants = constants or {}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        out: list[str] = []
        for element in node.elts:
            out.extend(_literal_strings(element, constants))
        return out
    if isinstance(node, ast.Name):
        value = constants.get(node.id)
        return [value] if value is not None else []
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _literal_strings(node.left, constants)
        right = _literal_strings(node.right, constants)
        if len(left) == 1 and len(right) == 1:
            return [left[0] + right[0]]
        return []
    return []


def _collect_constants(
    statements: Iterable[ast.stmt], constants: dict[str, str]
) -> dict[str, str]:
    """Add every ``NAME = "literal"`` of these statements to ``constants``, in order."""
    for node in statements:
        targets: list[ast.Name]
        value: ast.expr | None
        if isinstance(node, ast.Assign):
            targets = [
                target for target in node.targets if isinstance(target, ast.Name)
            ]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets, value = [node.target], node.value
        else:
            continue
        if not targets or value is None:
            continue
        strings = _literal_strings(value, constants)
        if len(strings) == 1:
            constants[targets[0].id] = strings[0]
    return constants


def _literals_from_file(path: str) -> list[str]:
    """Return the literal ``base_url`` values declared in a source file.

    Every shipped source declares ``base_url`` as a literal or from string constants in the
    same file (module-level or class-level), so a static scan is enough to pick the file for
    a host without importing anything. A source the scan cannot read is unreachable through
    the lazy path, which is what the registry lint (`tests/test_source_keys.py`) asserts.
    """
    try:
        with open(path, "r", encoding="utf-8") as fp:
            tree = ast.parse(fp.read(), path)
    except OSError, SyntaxError:
        return []
    module_constants = _collect_constants(tree.body, {})
    values: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        constants = _collect_constants(node.body, dict(module_constants))
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                targets = stmt.targets
            elif isinstance(stmt, ast.AnnAssign):
                targets = [stmt.target]
            else:
                continue
            if not any(isinstance(t, ast.Name) and t.id == "base_url" for t in targets):
                continue
            if stmt.value is None:
                continue
            values.extend(_literal_strings(stmt.value, constants))
    return values


def _ensure_index() -> None:
    global _index_built
    if _index_built:
        return
    for path in _iter_source_files():
        for base in _literals_from_file(path):
            base = base.strip().lower().rstrip("/")
            if not base:
                continue
            if "://" not in base:
                base = "http://" + base
            for key in _host_keys(base):
                _index_hosts.setdefault(key, path)
    _index_built = True
    logger.debug("Indexed %d source host(s)", len(_index_hosts))


def _host_keys(url: str) -> Iterable[str]:
    host = urlparse(url).hostname
    if not host:
        return
    yield host
    if host.startswith("www."):
        yield host[4:]
    else:
        yield "www." + host


def _load_source_file(path: str) -> None:
    if path in _loaded_files:
        return
    _loaded_files.add(path)
    try:
        module = _import_module_from_path(path)
    except Exception as e:  # noqa: BLE001 -- optional dependency/layout fallback: any import failure selects the fallback binding
        logger.warning("Failed to import source %s: %s", path, e)
        return
    if module is not None:
        _apply_module(path, module)


def _lookup(host: str) -> type[Crawler] | None:
    if host in crawler_map:
        return crawler_map[host]
    # Fall back to a hostname match that allows subdomains. Never compare the
    # raw URL prefix: `https://site.com@169.254.169.254/` starts with the
    # registered base_url but resolves to a different host (SSRF).
    host = host.lower().lstrip(".")
    for registered, cls in crawler_map.items():
        if "://" in registered:
            continue
        registered = registered.lower().lstrip(".")
        if host == registered or host.endswith("." + registered):
            return cls
    return None


def _is_usable(cls: type[Crawler]) -> bool:
    """A source disabled for a ``disable_reason`` (Cloudflare, closed, app-only…)
    has no working ``read_novel_info``; treating it as unresolved gives the user
    a clean "no crawler" error instead of an ``NotImplementedError`` crash."""
    return not getattr(cls, "is_disabled", False) and not getattr(
        cls, "disable_reason", None
    )


def get_crawler_by_url(url: str) -> type[Crawler] | None:
    host = urlparse(url).hostname
    if not host:
        return None
    load_disabled()
    if normalize_source_name(host) in disabled_map:
        # Disabled in `disabled.yaml`: no crawler exists for this host, and
        # the row is the answer to "why not" — `get_disabled_entry` carries it. Only an
        # exact host blocks here: a crawler on a subdomain of a disabled host still
        # serves its own host, exactly as a disabled stub never shadowed one.
        return None

    # Hot download path: import just the one source that owns this host.
    if not _loaded:
        _ensure_index()
        host_key = host.lower().lstrip(".")
        path = _index_hosts.get(host_key)
        if path is None:
            for registered, candidate in _index_hosts.items():
                if host_key == registered or host_key.endswith("." + registered):
                    path = candidate
                    break
        if path is None:
            # The index covers every literal base_url, so no source owns this host.
            return None
        _load_source_file(path)
        cls = _lookup(host)
        return cls if cls is not None and _is_usable(cls) else None

    load_sources()
    cls = _lookup(host)
    return cls if cls is not None and _is_usable(cls) else None


def prepare_crawler(url: str) -> Crawler:
    """Instantiate the right crawler for the given novel URL."""
    crawler_type = get_crawler_by_url(url)
    if crawler_type is None:
        host = urlparse(url).hostname
        raise ValueError(f"No crawler available for host: {host}")

    crawler = crawler_type()
    crawler.novel_url = url
    crawler.home_url = "{0.scheme}://{0.hostname}/".format(urlparse(url))
    crawler.initialize()

    if getattr(crawler, "login_required", False):
        username, password = crawler.get_credentials()
        if username:
            crawler.login(username, password)

    return crawler
