"""Admin action factories shared by the admin modules."""

from collections.abc import Callable
from typing import Any

from django.contrib import admin
from django.contrib.admin import ModelAdmin
from django.db.models import QuerySet
from django.http import HttpRequest


def update_action(
    description: str, message: str, **updates: Any
) -> Callable[[ModelAdmin[Any], HttpRequest, QuerySet[Any]], None]:
    """Admin action that sets ``updates`` on the selected rows.

    ``message`` is formatted with the number of rows updated.
    """

    def action(
        modeladmin: ModelAdmin[Any],
        request: HttpRequest,
        queryset: QuerySet[Any],
    ) -> None:
        updated = queryset.update(**updates)
        modeladmin.message_user(request, message.format(updated))

    return admin.action(description=description)(action)
