from rest_framework.authentication import TokenAuthentication

from auth_app.models import ApiToken


class ApiTokenAuthentication(TokenAuthentication):
    """DRF ``TokenAuthentication`` bound to ``ApiToken`` (same header, same table).

    Exists only for DRF's DefaultRouter root at GET / (the last DRF route).
    Deleted in step F2, when that route moves to Ninja.

    The stock class resolves ``rest_framework.authtoken.models.Token`` lazily,
    which is abstract once that app is no longer installed.
    """

    model = ApiToken
