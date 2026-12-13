from typing import NoReturn

from rest_framework.exceptions import PermissionDenied


def forbidden(detail: str) -> NoReturn:
    raise PermissionDenied(detail)
