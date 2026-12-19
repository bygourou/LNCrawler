"""Discover and register every Ninja router on ``ninja_api``.

Importing this package (in ``api_project.urls`` and in the ``export_openapi``
command) is what puts the operations on the API and therefore into the
URLconf and the merged OpenAPI schema.

Discovery replaces the hand-maintained registry: every module in this
package is imported in sorted name order (so registration — and thus
OpenAPI/URL order — is deterministic, alphabetical by module) and its
module-level ``router`` (a ``ninja.Router``) is registered on
``ninja_api`` with prefix ``""``. A public module without such a
``router`` is a clear error, not a silent skip: define
``router = Router()`` in it, or make it a private helper by giving it
a leading ``_`` — ``_*`` modules are skipped here and imported
directly by the domain modules that need them.

Adding a domain is therefore just dropping ``routers/<domain>.py``
with a module-level ``router = Router()`` next to the existing ones:
no line to add here, and parallel branches no longer conflict in
this file.
"""

import importlib
import pkgutil
from typing import Any

from ninja import Router

from api_project.ninja_api import ninja_api


def _register_domain_routers() -> None:
    """Mount every public module's ``router`` on ``ninja_api``, sorted by name.

    Registration must happen exactly once: importing this package is
    the trigger, and the guard below keeps a reload or a second import
    under another name from mounting the same router twice (Ninja
    refuses a duplicate mount).
    """
    mounted: Any = getattr(ninja_api, "_routers", None) or []
    already_registered: set[int] = {id(registered) for _prefix, registered in mounted}
    modules = sorted(pkgutil.iter_modules(__path__), key=lambda info: info.name)
    for module_info in modules:
        if module_info.name.startswith("_"):
            continue
        module = importlib.import_module(f".{module_info.name}", __package__)
        router = getattr(module, "router", None)
        if not isinstance(router, Router):
            raise TypeError(
                f"lncrawler_api.routers.{module_info.name} has no module-level "
                "`router` (a ninja.Router) to register; add "
                "`router = Router()` to it, or rename the module with a "
                "leading '_' if it is a private helper."
            )
        if id(router) in already_registered:
            continue
        ninja_api.add_router("", router)
        already_registered.add(id(router))


_register_domain_routers()
