from typing import TYPE_CHECKING

from django.contrib.auth.models import AbstractBaseUser, AbstractUser, AnonymousUser
from django.db.models import Q

UserLike = AbstractUser | AnonymousUser | AbstractBaseUser | None

from lncrawler_api.models.users_models import Friendship

if TYPE_CHECKING:
    from auth_app.models import CustomUser


def are_friends(a: UserLike, b: UserLike) -> bool:
    """True when two authenticated users have an accepted friendship."""
    if not a or not b:
        return False
    if not getattr(a, "is_authenticated", False) or not getattr(
        b, "is_authenticated", False
    ):
        return False
    if a.pk == b.pk:
        return False
    return (
        Friendship.objects.filter(status=Friendship.ACCEPTED)
        .filter(Q(requester=a, addressee=b) | Q(requester=b, addressee=a))
        .exists()
    )


def can_view(viewer: UserLike, owner: CustomUser, section: str) -> bool:
    """Whether `viewer` may see `section` of `owner`'s profile."""
    if (
        viewer is not None
        and getattr(viewer, "is_authenticated", False)
        and viewer.pk == owner.pk
    ):
        return True
    visibility = owner.visibility(section)
    if visibility == "public":
        return True
    if visibility == "friends":
        return are_friends(viewer, owner)
    return False
