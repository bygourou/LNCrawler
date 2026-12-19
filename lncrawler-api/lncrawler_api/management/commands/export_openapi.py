"""Write the committed OpenAPI document (``lncrawler-api/openapi.yaml``).

``scripts/api.mjs`` runs this command, then Orval on its output -- so ``sync``,
``check`` and the commit hook all enforce the same document, collision check
included. The document is ``api_project.openapi_merge.BASE_DOCUMENT`` with
every Ninja operation merged in; see that module for the rules.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from api_project.ninja_api import ninja_api
from api_project.openapi_merge import MergeCollisionError, build_openapi
from api_project.openapi_yaml import dump_openapi


class Command(BaseCommand):
    help = "Write the OpenAPI 3.0 document built from the Ninja routes to --out"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--out", required=True, help="YAML file to write")

    def handle(self, *args: Any, out: str, **options: Any) -> None:
        # Importing registers the Ninja routers on ninja_api (the same
        # side effect api_project.urls relies on).
        from lncrawler_api import routers  # noqa: F401 -- registers every router

        try:
            document, report = build_openapi(
                ninja_api.get_openapi_schema(path_prefix="")
            )
        except MergeCollisionError as exc:
            raise CommandError(str(exc)) from exc
        with open(out, "wb") as handle:
            handle.write(dump_openapi(document))
        for label, names in report.items():
            if names:
                self.stdout.write(f"export_openapi: {label}: {', '.join(names)}")
