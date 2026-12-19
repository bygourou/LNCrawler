from typing import NoReturn

from lncrawler_api.api_errors import PermissionDenied


def forbidden(detail: str) -> NoReturn:
    raise PermissionDenied(detail)
