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

from typing import Any

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from api_project.error_views import handler404, handler500  # noqa: F401 -- Django looks both up on this module

urlpatterns: list[Any] = [
    path("admin/", admin.site.urls),
    path("", include("lncrawler_api.urls")),
    path("auth/", include("auth_app.urls")),
]

# handler404/handler500 above are looked up on this module by Django
# (they only take effect with DEBUG=False).
urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
urlpatterns += static(settings.LNCRAWL_URL, document_root=settings.LNCRAWL_OUTPUT_PATH)
