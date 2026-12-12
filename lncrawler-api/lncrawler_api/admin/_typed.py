"""Subscriptable aliases for the generic bases django-stubs declares.

django-stubs makes ``ModelAdmin[Model]``, ``TabularInline[Child, Parent]`` and
friends generic, but Django's runtime classes define no ``__class_getitem__``:
subscripting them in a class base raises ``TypeError`` at import (which also
breaks the mypy django plugin, whose setup imports the admin). These generic
subclasses are subscriptable at runtime and carry the parameters for the
type checkers.
"""

from django.contrib.admin import ModelAdmin, TabularInline
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import AbstractUser
from django.core.paginator import Paginator
from django.db.models import Model
from django.forms import ModelForm


class TypedModelAdmin[ModelT: Model](ModelAdmin):  # type: ignore[type-arg]  # runtime base is not subscriptable; the parameter rides on the subclass
    """``ModelAdmin`` that accepts its model parameter at runtime."""


class TypedTabularInline[ChildModelT: Model, ParentModelT: Model](
    TabularInline  # type: ignore[type-arg]  # runtime base is not subscriptable; the parameters ride on the subclass
):
    """``TabularInline`` that accepts its model parameters at runtime."""


class TypedUserAdmin[UserT: AbstractUser](UserAdmin):  # type: ignore[type-arg]  # runtime base is not subscriptable; the parameter rides on the subclass
    """``UserAdmin`` that accepts its user-model parameter at runtime."""


class TypedModelForm[ModelT: Model](ModelForm):  # type: ignore[type-arg]  # runtime base is not subscriptable; the parameter rides on the subclass
    """``ModelForm`` that accepts its model parameter at runtime."""


class TypedPaginator[ItemT](Paginator):  # type: ignore[type-arg]  # runtime base is not subscriptable; the parameter rides on the subclass
    """``Paginator`` that accepts its item parameter at runtime."""
