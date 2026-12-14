"""
URL configuration for api_project project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
from django.urls.resolvers import URLPattern, URLResolver
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

import functools
from collections.abc import Callable
from typing import Any, cast

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import include, path
from django.urls.resolvers import URLPattern

from api_project.error_views import handler404, handler500  # noqa: F401 -- Django looks both up on this module
from api_project.ninja_api import ninja_api
from lncrawler_api import routers  # noqa: F401 -- importing registers the Ninja routers on ninja_api

# Ninja 1.8's ``api.urls`` is a legacy (patterns, app_name, namespace)
# 3-tuple that Django 6's include() rejects; unpack it. Its root pattern
# (name="api-root", serving the API title/links page at "") is dropped so
# it cannot shadow the DRF router root -- the merged schema is generated
# with path_prefix="" instead (see the merge_openapi command).
_ninja_patterns, _ninja_app_name, _ninja_namespace = ninja_api.urls
_ninja_patterns = [p for p in _ninja_patterns if getattr(p, "name", None) != "api-root"]


def _json_405(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Render wrong-method responses in the DRF JSON contract.

    Ninja answers a method its operations don't serve with a plaintext
    405; DRF answered ``{"detail": 'Method "X" not allowed.',
    "code": "method_not_allowed"}`` and kept the ``Allow`` header Ninja
    already sets. Wrap each Ninja callback so the shape matches, whatever
    the route.
    """

    @functools.wraps(view)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        response = view(request, *args, **kwargs)
        if response.status_code == 405:
            json_response = JsonResponse(
                {
                    "detail": f'Method "{request.method}" not allowed.',
                    "code": "method_not_allowed",
                },
                status=405,
            )
            allow = response.headers.get("Allow")
            if allow:
                json_response.headers["Allow"] = allow
            return json_response
        return response

    # Ninja views are csrf_exempt as a plain function attribute; preserve it.
    cast(Any, wrapped).csrf_exempt = True
    return wrapped


_ninja_patterns = [
    URLPattern(
        p.pattern,
        _json_405(cast(Callable[..., HttpResponse], p.callback)),
        p.default_args,
        p.name,
    )
    if isinstance(p, URLPattern) and p.callback is not None
    else p
    for p in _ninja_patterns
]

urlpatterns: list[Any] = [
    path("admin/", admin.site.urls),
    # Ninja operations first: ported routes must win over the DRF includes.
    path("", include((_ninja_patterns, _ninja_app_name), namespace=_ninja_namespace)),
    path("", include("lncrawler_api.urls")),
    path("auth/", include("auth_app.urls")),
]

# handler404/handler500 above are looked up on this module by Django
# (they only take effect with DEBUG=False).
urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
urlpatterns += static(settings.LNCRAWL_URL, document_root=settings.LNCRAWL_OUTPUT_PATH)
