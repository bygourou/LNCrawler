from django.contrib import admin

from lncrawler_api.admin._typed import TypedModelAdmin
from lncrawler_api.models import AuthorAlias


@admin.register(AuthorAlias)
class AuthorAliasAdmin(TypedModelAdmin[AuthorAlias]):
    list_display = ("name", "author", "created_at")
    search_fields = ("name", "author__name")
    raw_id_fields = ("author",)
