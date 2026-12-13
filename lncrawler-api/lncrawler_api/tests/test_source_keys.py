"""Source and chapter identity, and the registry lint.

`Crawler.key` is *derived* — the normalized host of the first `base_url` — so a
changed `base_url` silently changes a source's identity. `sources/keys.lock` is the guard:
it holds every key with the file it belongs to, and a key may be **added**, never changed or
removed. When this test fires, the fix is a `key = "..."` override in the class body (the
site moved, the identity did not), never an edit of the existing line.

Adding a source means adding its line. Regenerate the main section with:

    docker exec lncrawler-crawler-1 python -c "
    import sys; sys.path.insert(0, '/app/lncrawler-crawler')
    from lncrawl.core.sources import load_sources
    from lncrawl.core.keys import lock_text
    open('/app/lncrawler-crawler/sources/keys.lock', 'w').write(lock_text(load_sources()))"

then re-append the tombstone section: one `<domain>\tdisabled.yaml` line per
`sources/disabled.yaml` row, under its `# Disabled stubs deleted...` header. The
`test_disabled_keys_are_tombstoned_not_removed` lint in this module checks the section
against the YAML, so a regeneration that drops it fails here, not silently.
"""

import ast
import importlib
from collections import defaultdict
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import urlsplit

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.utils.lncrawler_paths import (
    normalize_source_name as api_normalize_source_name,
)

ensure_crawler_on_path()
from lncrawl.constants import SOURCES_DIR
from lncrawl.core import keys
from lncrawl.core import sources as sources_module
from lncrawl.core.crawler import Crawler
from lncrawl.core.sources import load_sources

LOCK_PATH = Path(SOURCES_DIR) / "keys.lock"

# The wording is fixed: a host change is a new identity, so the advice is an override,
# never an edit of the lock line (that is the one change the invariant forbids).
OVERRIDE_ADVICE = (
    'a source\'s identity changed: add a `key = "..."` override to the class body — never '
    "edit or remove a line of keys.lock for an existing source."
)
REGENERATE_ADVICE = (
    "keys.lock is out of date for new or moved source files only (no identity changed): "
    "regenerate it (see this module's docstring)."
)
TOMBSTONE_HEADER = "# Disabled stubs deleted"
# Losing the header (or the whole section) is not a changed identity: the tombstone
# lines land in the main section, `removed` fills with the disabled domains, and the
# identity advice would send an author to invent a `key` override for a deleted stub.
TOMBSTONE_MISSING_ADVICE = (
    "keys.lock is missing its `# Disabled stubs deleted…` tombstone section: "
    "re-append one `<domain>\tdisabled.yaml` line per sources/disabled.yaml row under "
    "that header — a missing tombstone section is not a changed source identity."
)


def _base_urls(crawler: type[Crawler]) -> list[str]:
    urls = crawler.base_url
    return [urls] if isinstance(urls, str) else list(urls)


class ChapterKeyTests(SimpleTestCase):
    def test_the_default_key_is_path_and_sorted_query_without_domain(self) -> None:
        cases = [
            ("https://site.com/n/1/ch-2/", "/n/1/ch-2"),
            ("https://site.com/n/1/ch-2", "/n/1/ch-2"),
            ("http://www.site.com/n/1/", "/n/1"),
            ("https://site.com/n/1?b=2&a=1", "/n/1?a=1&b=2"),
            ("https://site.com/n/1/?b=2&a=1", "/n/1?a=1&b=2"),
            ("https://site.com/n/1?ref=x", "/n/1"),
            ("https://site.com/n/1?utm_source=x&utm_medium=y", "/n/1"),
            ("https://site.com/n/1?fbclid=1&gclid=2&utm_campaign=3&a=1", "/n/1?a=1"),
            ("https://site.com/n/1#chapter-2", "/n/1"),
            ("https://site.com/n/1/?a=1#top", "/n/1?a=1"),
            # Port and userinfo are part of the netloc, which the key drops.
            ("https://site.com:8080/n/1", "/n/1"),
            ("https://user:pw@site.com/n/1", "/n/1"),
            # No path at all is the site's home page, which is a real (if odd) key.
            ("https://site.com", "/"),
            # No URL, no identity: `ChapterRecord.key` rejects the empty string, so the bug
            # surfaces there instead of every URL-less chapter sharing `/`.
            ("", ""),
            (None, ""),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                # chapter_key also pins the None case: no URL, no identity.
                self.assertEqual(keys.chapter_key(cast(str, url)), expected)

    def test_a_key_never_exceeds_the_column(self) -> None:
        long_url = (
            "https://site.com/"
            + "a" * 400
            + "?"
            + "&".join(f"p{i}=1" for i in range(200))
        )
        key = keys.chapter_key(long_url)
        self.assertEqual(len(key), keys.MAX_KEY_LENGTH)
        self.assertTrue(key.startswith("/" + "a" * 100))
        self.assertNotIn("site.com", key)

    def test_two_long_keys_that_share_their_first_500_characters_stay_distinct(
        self,
    ) -> None:
        # A collision here is a `chapter_key_uniq` violation the import cannot repair: the
        # head alone would make these one chapter, so the tail is hashed into the key.
        prefix = "/" + "a" * 600
        self.assertNotEqual(
            keys.chapter_key(prefix + "?id=1"), keys.chapter_key(prefix + "?id=2")
        )
        self.assertNotEqual(
            keys.chapter_key("https://site.com" + prefix),
            keys.chapter_key("https://site.com" + prefix + "b"),
        )

    def test_a_long_path_does_not_swallow_the_query(self) -> None:
        # The truncation runs on the whole key, not on the path: `?id=1` and `?id=2` are two
        # different chapters and must not become one.
        path = "https://site.com/" + "a" * 600
        self.assertNotEqual(
            keys.chapter_key(path + "?id=1"), keys.chapter_key(path + "?id=2")
        )

    def test_a_key_is_stable_across_domains_and_tracking_visits(self) -> None:
        # The two properties the whole item is about: no domain, no tracking parameters.
        self.assertEqual(
            keys.chapter_key("https://site.com/n/1/ch-2?utm_source=x"),
            keys.chapter_key("https://mirror.org/n/1/ch-2"),
        )


class SourceKeyTests(SimpleTestCase):
    def test_the_crawler_copy_agrees_with_the_api(self) -> None:
        # The crawler is Django-free, so `keys.normalize_source_name` repeats the API's
        # `sanitize()` + `.lower()`; these two must never drift.
        names = [
            "novelfull.com",
            "www.novelfull.com",
            "WWW.NovelFull.COM",
            "novel-full.com",
            "novel_up.com",
            "novel.dek-d.com",
            "truyen.tangthuvien.vn",
            "99csw.com",
            "ex Libris .com",
            "some name.org",
            "www.",
            "",
            " http://Site.COM ",
        ]
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(
                    keys.normalize_source_name(name), api_normalize_source_name(name)
                )

    def test_a_source_key_is_the_first_host(self) -> None:
        self.assertEqual(keys.source_key("https://www.novelfull.com/"), "novelfull.com")
        self.assertEqual(
            keys.source_key(["https://novelfull.com", "https://novelfull.net"]),
            "novelfull.com",
        )
        self.assertEqual(keys.source_key(""), "")

    def test_the_defaults_of_the_crawler_surface(self) -> None:
        self.assertIs(Crawler.chapter_key, keys.chapter_key)
        self.assertEqual(Crawler.job_deadline, 21600)
        self.assertEqual(Crawler.key, "")

    def test_a_source_overrides_them_by_defining_them(self) -> None:
        class Rewritten(Crawler):
            base_url = "https://site.com"
            job_deadline = 3600

            def chapter_key(self, url: str) -> str:  # ty: ignore[incompatible-attribute-override]  # base chapter_key is a staticmethod; sources override it as an instance method
                return url.rsplit("/", 1)[-1]

        instance = object.__new__(Rewritten)
        self.assertEqual(instance.chapter_key("https://site.com/n/12"), "12")
        self.assertEqual(Rewritten.job_deadline, 3600)
        # The override does not leak into the base class.
        self.assertIs(Crawler.chapter_key, keys.chapter_key)


class RegistrationTests(SimpleTestCase):
    """The `_register` rules, on throwaway classes (the registry is restored)."""

    def setUp(self) -> None:
        self._list = list(sources_module.crawler_list)
        self._map = dict(sources_module.crawler_map)
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        sources_module.crawler_list[:] = self._list
        sources_module.crawler_map.clear()
        sources_module.crawler_map.update(self._map)

    def test_the_key_is_the_host_of_the_first_base_url(self) -> None:
        class Source(Crawler):
            base_url: ClassVar[list[str]] = [  # ty: ignore[incompatible-mutable-override]  # a list-only base_url is this fixture's point; mypy accepts the narrowing
                "https://WWW.Example.COM/",
                "https://example.net/",
            ]

        sources_module._register(Source)
        self.assertEqual(Source.key, "example.com")
        self.assertEqual(
            Source.base_url, ["https://www.example.com", "https://example.net"]
        )

    def test_an_explicit_key_is_kept(self) -> None:
        class Source(Crawler):
            base_url = "https://example.com"
            key = "the-real-name"

        sources_module._register(Source)
        self.assertEqual(Source.key, "the-real-name")

    def test_a_subclass_on_another_domain_gets_its_own_key(self) -> None:
        # `cls.__dict__` on purpose: inheriting the parent's key would merge two sites.
        class Parent(Crawler):
            base_url = "https://parent.example"

        class Child(Parent):
            base_url = "https://child.example"

        sources_module._register(Parent)
        sources_module._register(Child)
        self.assertEqual(Parent.key, "parent.example")
        self.assertEqual(Child.key, "child.example")

    def test_a_key_written_on_a_parent_class_is_not_inherited(self) -> None:
        # The flip side, and the reason SOURCE_GUIDE says so: an override belongs on the
        # class that owns the site.
        class Parent(Crawler):
            base_url = "https://parent.example"
            key = "shared-identity"

        class Child(Parent):
            base_url = "https://child.example"

        sources_module._register(Parent)
        sources_module._register(Child)
        self.assertEqual(Parent.key, "shared-identity")
        self.assertEqual(Child.key, "child.example")


class RegistryLintTests(SimpleTestCase):
    """Duplicate host, the committed `keys.lock`, a statically indexed `base_url`, v2 count."""

    crawlers: ClassVar[list[type[Crawler]]]
    _trees: ClassVar[dict[str, Any]]
    overridden: ClassVar[set[str]]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.crawlers = load_sources()
        cls._trees = {}
        # A class that writes `key = "..."` in its own body overrides the derived key.
        cls.overridden = {
            crawler.__name__
            for crawler in cls.crawlers
            if "key" in cls._declared(crawler)
        }

    @classmethod
    def _declared(cls, crawler: type[Crawler]) -> set[str]:
        """The names the class body assigns: what the source says, before `_register` runs."""
        path = crawler.file_path
        cache_key = f"{path}:{crawler.__name__}"
        if cache_key in cls._trees:
            return cast(set[str], cls._trees[cache_key])
        if path not in cls._trees:
            cls._trees[path] = ast.parse(Path(path).read_text(encoding="utf-8"))
        targets: set[str] = set()
        for node in cls._trees[path].body:
            if isinstance(node, ast.ClassDef) and node.name == crawler.__name__:
                for statement in node.body:
                    if isinstance(statement, ast.Assign):
                        targets.update(
                            getattr(target, "id", "") for target in statement.targets
                        )
                    elif isinstance(statement, ast.AnnAssign):
                        targets.add(getattr(statement.target, "id", ""))
                break
        cls._trees[cache_key] = targets
        return targets

    def test_every_key_is_derived_from_the_first_host(self) -> None:
        # 466 crawlers: 465 enabled + wtrlab (disabled in code); the
        # other 238 disabled sites are disabled.yaml rows, not crawlers.
        self.assertGreater(len(self.crawlers), 400)
        for crawler in self.crawlers:
            with self.subTest(source=crawler.__name__):
                self.assertTrue(crawler.key)
                if crawler.__name__ not in self.overridden:
                    # Derived, never a literal, unless the site exposes another id.
                    # No source in the catalogue overrides it today; the skip keeps this test
                    # honest the day one does.
                    self.assertEqual(
                        crawler.key, keys.source_key(_base_urls(crawler)[0])
                    )

    def test_no_two_sources_share_a_key(self) -> None:
        seen = defaultdict(list)
        for crawler in self.crawlers:
            seen[crawler.key].append(crawler.__name__)
        duplicates = {key: names for key, names in seen.items() if len(names) > 1}
        self.assertEqual(
            duplicates,
            {},
            "two crawlers derived the same key: give one a `key` override",
        )

    def test_the_crawler_copy_agrees_with_the_api_on_every_real_host(self) -> None:
        # The fixed list above is the interesting shapes; this is the whole catalogue.
        for crawler in self.crawlers:
            if crawler.__name__ in self.overridden:
                continue
            host = urlsplit(_base_urls(crawler)[0]).hostname or ""
            with self.subTest(source=crawler.__name__):
                self.assertEqual(api_normalize_source_name(host), crawler.key)

    def test_no_two_sources_claim_the_same_host(self) -> None:
        hosts = defaultdict(set)
        for crawler in self.crawlers:
            for url in _base_urls(crawler):
                hosts[urlsplit(url).hostname].add(crawler.__name__)
        duplicates = {host: names for host, names in hosts.items() if len(names) > 1}
        self.assertEqual(
            duplicates, {}, "one host, two crawlers: remove one or namespace it"
        )

    def test_every_source_file_registers_a_crawler(self) -> None:
        # A file the walk skips, or a class the walk does not see (a factory, a filtered
        # `__module__`), leaves a source that silently does nothing.
        self.assertEqual(
            {crawler.file_path for crawler in self.crawlers},
            set(sources_module._iter_source_files()),
        )

    def test_every_source_is_reachable_through_the_static_index(self) -> None:
        # the literal `base_url`, as it is actually used: the lazy lookup imports a source
        # from a static scan alone. A `base_url` the scan cannot read leaves the source
        # unreachable (`prepare_crawler` raises "No crawler available for host") even though
        # a full walk loads it, so a literal or a same-file string constant is required.
        for crawler in self.crawlers:
            literals = sources_module._literals_from_file(crawler.file_path)
            indexed = {
                urlsplit(url if "://" in url else "http://" + url).hostname
                for url in literals
            }
            with self.subTest(source=crawler.__name__):
                self.assertTrue(
                    literals,
                    "the class body declares no readable `base_url`: write it as a literal or "
                    "from a string constant of the same file, else the lazy lookup misses it",
                )
                for url in _base_urls(crawler):
                    self.assertIn(
                        urlsplit(url).hostname,
                        indexed,
                        f"{url} is not statically indexed: the lazy lookup cannot find this source",
                    )

    @staticmethod
    def _parse_lock(text: str) -> dict[str, str]:
        pairs = {}
        for line in text.strip().splitlines():
            if line and not line.startswith("#"):
                key, _, path = line.partition("\t")
                pairs[key] = path
        return pairs

    @staticmethod
    def _lock_sections(text: str) -> tuple[str, str]:
        """(main section, tombstone section) of keys.lock — the tombstones start at
        the `# Disabled stubs deleted...` header and run to the end of the file."""
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if line.startswith("# Disabled stubs deleted"):
                main = "\n".join(lines[:index])
                return (main + "\n" if main else main), "\n".join(lines[index:])
        return text, ""

    def _tombstones(self) -> dict[str, str]:
        # key -> path, not keys alone: a tombstone line pointing at any other file
        # (even a live `.py`) must fail, so the path is part of what is asserted.
        _main, tombstones = self._lock_sections(LOCK_PATH.read_text(encoding="utf-8"))
        return self._parse_lock(tombstones)

    @staticmethod
    def _has_tombstone_header(text: str) -> bool:
        return any(line.startswith(TOMBSTONE_HEADER) for line in text.splitlines())

    def _lock_buckets(self) -> dict[str, Any]:
        """What differs between the committed lock and the registry, by kind."""
        text = LOCK_PATH.read_text(encoding="utf-8")
        committed, _tombstones = self._lock_sections(text)
        derived = keys.lock_text(self.crawlers)
        before, after = self._parse_lock(committed), self._parse_lock(derived)
        before_by_path = {path: key for key, path in before.items()}
        after_by_path = {path: key for key, path in after.items()}
        return {
            # No header, but `disabled.yaml` lines are in the main section: the
            # section was lost, its lines were not — report that, not a changed identity.
            "tombstone_missing": (
                not self._has_tombstone_header(text)
                and "disabled.yaml" in before.values()
            ),
            "same": committed == derived,
            # Same file, another key: the host moved under the crawler.
            "identity_changed": sorted(
                (path, before_by_path[path], after_by_path[path])
                for path in set(before_by_path) & set(after_by_path)
                if before_by_path[path] != after_by_path[path]
            ),
            "removed": sorted(set(before) - set(after)),
            # Same key, another file: a rename, which costs nothing.
            "renamed": sorted(
                (key, before[key], after[key])
                for key in set(before) & set(after)
                if before[key] != after[key]
            ),
            "added": sorted(set(after) - set(before)),
        }

    def test_the_committed_key_lock_matches_the_registry(self) -> None:
        buckets = self._lock_buckets()
        if buckets["tombstone_missing"]:
            self.fail(TOMBSTONE_MISSING_ADVICE)
        if buckets["same"]:
            return
        if buckets["identity_changed"] or buckets["removed"]:
            self.fail(
                f"{OVERRIDE_ADVICE} Identity changed: {buckets['identity_changed']}. "
                f"Removed: {buckets['removed']}."
            )
        self.fail(
            f"{REGENERATE_ADVICE} Added: {buckets['added']}. Renamed: {buckets['renamed']}."
        )

    def test_disabled_keys_are_tombstoned_not_removed(self) -> None:
        # Deleting a disabled stub removes its crawler but not its key. The key
        # moves to the lock's tombstone section in the same change as its disabled.yaml
        # row, so the section and the YAML name exactly the same set — a key that
        # vanishes from both, or a row without a tombstone, fails here.
        from lncrawl.core.sources import load_disabled

        rows = load_disabled(force=True)
        if rows and not self._has_tombstone_header(
            LOCK_PATH.read_text(encoding="utf-8")
        ):
            self.fail(TOMBSTONE_MISSING_ADVICE)
        tombstoned = self._tombstones()
        # Key and path together: the section names exactly the YAML domains, each as
        # `<domain>\tdisabled.yaml` — a line pointing at any other file fails here.
        self.assertEqual(tombstoned, {row.domain: "disabled.yaml" for row in rows})
        main_keys = set(
            self._parse_lock(
                self._lock_sections(LOCK_PATH.read_text(encoding="utf-8"))[0]
            )
        )
        self.assertFalse(set(tombstoned) & main_keys)
        self.assertFalse(set(tombstoned) & {crawler.key for crawler in self.crawlers})

    def test_no_disabled_yaml_host_is_also_a_crawler(self) -> None:
        # A host disabled in the YAML must not also be a live crawler,
        # and every YAML host must already be normalized (the API's copy included).
        from lncrawl.core.sources import load_disabled

        claimed = set()
        for crawler in self.crawlers:
            claimed.add(keys.normalize_source_name(crawler.key))
            claimed.add(keys.normalize_source_name(crawler.source_name or ""))
            for url in _base_urls(crawler):
                claimed.add(keys.normalize_source_name(urlsplit(url).hostname or ""))
        for row in load_disabled(force=True):
            for handle in row.handles:
                with self.subTest(domain=row.domain):
                    self.assertEqual(handle, api_normalize_source_name(handle))
                    self.assertNotIn(handle, claimed)

    def test_a_changed_host_fails_with_the_advice_not_the_lock_edit(self) -> None:
        # The wording is explicit: a changed host is a new identity, so the message
        # must point at a `key` override. "Update keys.lock" is the one fix that breaks it.
        crawler = self.crawlers[0]
        original = crawler.key
        try:
            crawler.key = "moved.example"
            with self.assertRaisesMessage(AssertionError, OVERRIDE_ADVICE):
                self.test_the_committed_key_lock_matches_the_registry()
        finally:
            crawler.key = original

    def test_a_moved_file_asks_for_a_regeneration_not_an_override(self) -> None:
        # The same message for a rename would send an author to invent a key for a source
        # whose identity never changed.
        crawler = self.crawlers[0]
        original = crawler.file_path
        try:
            crawler.file_path = original + ".moved"
            with self.assertRaisesMessage(AssertionError, REGENERATE_ADVICE):
                self.test_the_committed_key_lock_matches_the_registry()
        finally:
            crawler.file_path = original

    def test_a_lazy_lookup_then_the_full_walk_keeps_every_source(self) -> None:
        # Both paths share one process: the walk must not lose the file the lazy path already
        # imported (`_loaded_files` is cleared for this), nor register anything twice.
        fresh = importlib.reload(sources_module)
        try:
            target = self.crawlers[0]
            lazy = fresh.get_crawler_by_url(_base_urls(target)[0])
            self.assertIsNotNone(lazy)
            crawlers = fresh.load_sources()
            self.assertEqual(
                len({crawler.file_path for crawler in crawlers}),
                len(list(fresh._iter_source_files())),
            )
            self.assertIn(lazy.file_path, {crawler.file_path for crawler in crawlers})
        finally:
            importlib.reload(sources_module).load_sources()
