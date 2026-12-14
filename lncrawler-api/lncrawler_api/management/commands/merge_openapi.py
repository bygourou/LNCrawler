"""Merge the DRF (spectacular) and Ninja schemas into one OpenAPI 3.0 file.

``scripts/api.mjs`` runs spectacular first (``--spectacular`` is its output),
then this command, then Orval on the merged result -- so ``sync``, ``check``
and the commit hook all enforce the same merge, component-collision check
included. See ``api_project.openapi_merge`` for the rules.
"""

from collections.abc import Callable
from typing import Any

import yaml
from django.core.management.base import BaseCommand, CommandError
from drf_spectacular.renderers import OpenApiYamlRenderer

from api_project.ninja_api import ninja_api
from api_project.openapi_merge import MergeCollisionError, merge_openapi


class Command(BaseCommand):
    help = "Merge a spectacular schema file with the Ninja schema (OpenAPI 3.0 out)"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--spectacular", required=True, help="Spectacular YAML in")
        parser.add_argument("--out", required=True, help="Merged YAML out")

    def handle(self, *args: Any, spectacular: str, out: str, **options: Any) -> None:
        # Importing registers the Ninja routers on ninja_api (the same
        # side effect api_project.urls relies on).
        from lncrawler_api import routers  # noqa: F401 -- registers every router

        with open(spectacular, encoding="utf-8") as handle:
            spectacular_schema = yaml.safe_load(handle)
        ninja_schema = ninja_api.get_openapi_schema(path_prefix="")
        try:
            merged, report = merge_openapi(spectacular_schema, ninja_schema)
        except MergeCollisionError as exc:
            raise CommandError(str(exc)) from exc
        # Spectacular's renderer is untyped; bind it through a Callable
        # alias so strict mypy accepts the call (same trick as schema.py).
        render: Callable[..., bytes] = OpenApiYamlRenderer().render
        rendered = render(merged, renderer_context={})
        with open(out, "wb") as handle:
            handle.write(rendered)
        for label, names in report.items():
            if names:
                self.stdout.write(f"merge_openapi: {label}: {', '.join(names)}")
