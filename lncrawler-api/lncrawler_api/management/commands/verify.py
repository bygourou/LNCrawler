"""`verify <source>`: one scorecard per source, in one run.

Exit 0 when the source passes and 1 when a gate check fails; the other checks are
informational and never move the exit code.

  # offline: the record of a source, its bodies read from the same folder
  python manage.py verify Lightnovels/<novel>/<source>/meta.json
  python manage.py verify <source>                  # any novel of that source in the library

  # live: one novel of one source, fetched now
  python manage.py verify sources/en/x/foo.py --live --url https://site/novel/x
  python manage.py verify https://site/novel/x --live
  python manage.py verify cyrisia.com --live --query "the storm"
  python manage.py verify en/w/witchculttranslation --live --url https://site/toc/ \
      --json /tmp/verify/witchculttranslation.json

The JSON scorecard goes to stdout after the text one unless `--json PATH` names a file.
"""

import json
import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from lncrawler_api.verify import VerifyError, verify_live, verify_offline


class Command(BaseCommand):
    help = "The scorecard of one source: a record offline, or one novel with --live."
    requires_system_checks = ()

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "source",
            help="a meta.json, a novel folder, or a source name (live: a source file or key)",
        )
        parser.add_argument("--live", action="store_true", help="fetch one novel now")
        parser.add_argument("--url", default=None, help="the novel URL of a live run")
        parser.add_argument(
            "--query", default=None, help="the search term of the `search` check"
        )
        parser.add_argument(
            "--name", default=None, help="the Crawler class of a source file"
        )
        parser.add_argument(
            "--json", dest="json_path", default=None, help="write the JSON here"
        )

    def handle(self, *args: str, **options: Any) -> None:
        try:
            scorecard = (
                verify_live(
                    options["source"],
                    url=options["url"],
                    query=options["query"],
                    name=options["name"],
                )
                if options["live"]
                else verify_offline(options["source"])
            )
        except VerifyError as error:
            self.stderr.write(f"verify: {error}")
            sys.exit(2)

        self.stdout.write(scorecard.to_text())
        payload = json.dumps(scorecard.to_json(), ensure_ascii=False, indent=2)
        if options["json_path"]:
            try:
                self._write_report(options["json_path"], payload)
            except OSError as error:
                # The report could not be written: the run's evidence is lost, so this
                # is "could not be made" (exit 2), not a pass/fail of the source.
                self.stderr.write(
                    f"verify: cannot write {options['json_path']}: {error}"
                )
                sys.exit(2)
        else:
            self.stdout.write("")
            self.stdout.write(payload)
        sys.exit(0 if scorecard.passes else 1)

    def _write_report(self, path: str, payload: str) -> None:
        """Write the JSON scorecard atomically, so a reader never sees half a report."""
        from lncrawl.utils.atomic import atomic_write

        atomic_write(path, payload)
        self.stdout.write(f"JSON: {path}")
