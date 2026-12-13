from django.contrib import admin

from ..models import AuthorAlias
from ._typed import TypedModelAdmin


@admin.register(AuthorAlias)
class AuthorAliasAdmin(TypedModelAdmin[AuthorAlias]):
    list_display = ("name", "author", "created_at")
    search_fields = ("name", "author__name")
    raw_id_fields = ("author",)
