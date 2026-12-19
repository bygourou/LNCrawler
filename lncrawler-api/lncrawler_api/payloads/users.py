"""User payloads (replacing the DRF ``UserSerializer``). Only the ``compact`` profile is ported: it is
the identity that review and reading-list payloads nest; ``me`` has no production caller."""

from typing import ClassVar

from auth_app.models import CustomUser
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads._repr import image_url
from lncrawler_api.utils.media_utils import absolute_media_url


class UserPayload(ProfiledPayload[CustomUser]):
    default_profile = "compact"
    profiles: ClassVar[dict[str, list[str]]] = {
        "compact": ["id", "username", "profile_pic"],
    }

    def get_id(self, obj: CustomUser) -> int:
        return int(obj.id)

    def get_username(self, obj: CustomUser) -> str:
        return str(obj.username)

    def get_profile_pic(self, obj: CustomUser) -> str | None:
        # DRF: the ImageField URL (context request), then UserSerializer's absolute_media_url.
        url = image_url(obj.profile_pic, self.context.get("request"))
        return absolute_media_url(url, self.context)
