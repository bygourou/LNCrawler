"""``ExternalSource.status = 'disabled'`` while the site's crawler is disabled.

Run at every deploy. The reverse direction matters as much as this one: a crawler repaired
and re-enabled must not leave its sources disabled forever, which would hide them from the
harvest for good. Idempotent — the second run writes nothing.

Fails open: a registry that cannot be read leaves every row as it is and only warns, because
the alternative a broken registry would produce is a site-wide disable.
"""

from typing import Any

from django.core.management.base import BaseCommand

from lncrawler_api.services.source_registry import load_registry, sync_disabled_statuses


class Command(BaseCommand):
    help = (
        "Set ExternalSource.status = 'disabled' for sources whose crawler is disabled, and "
        "clear it once the crawler is enabled again. Idempotent."
    )

    def handle(self, *args: str, **options: Any) -> None:
        registry = load_registry()
        if registry is None:
            self.stdout.write(
                self.style.WARNING(
                    "registry failed to load: every source keeps its status"
                )
            )
            return
        disabled, cleared = sync_disabled_statuses(registry)
        self.stdout.write(
            f"status -> disabled: {disabled}; disabled -> alive: {cleared}"
        )
