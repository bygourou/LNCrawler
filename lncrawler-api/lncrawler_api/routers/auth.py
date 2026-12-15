"""Auth operations (register, login, profile, password flows) as Ninja.

Ported from ``auth_app.views``; operation ids, tags, url names,
status codes and error bodies are pinned to the DRF originals (see
``tests/test_auth.py``). Public operations use ``OptionalAuth`` --
DRF's ``AllowAny`` still ran the token/session authenticators, so a
present-but-invalid token 401s, a session POST without CSRF 403s,
and an authenticated caller skips the anonymous throttles.
"""

from typing import Annotated, Any, cast

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.http import HttpRequest
from ninja import Body, Router
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.schemas.auth import (
    AuthToken,
    AuthTokenUser,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    PatchedUserMeRequest,
    PrivacyLevelEnum,
    PrivacySettings,
    RegisterRequest,
    ResetPasswordRequest,
    ShowR18Enum,
    SocialLinks,
    UserExists,
    UserMe,
    UserMeRequest,
)
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.services.auth import (
    change_password,
    chapters_counts,
    forgot_password,
    login_user,
    logout_user,
    pinned_novel_list,
    register_user,
    reset_password,
    update_profile,
    user_exists,
)
from lncrawler_api.services.rate_limit import ScopedAnonRateThrottle
from lncrawler_api.utils.media_utils import absolute_media_url
from lncrawler_api.utils.social_links import SOCIAL_LINK_KEYS

router = Router()


# DRF accepted JSON, form and multipart bodies on every auth post
# (its default parsers); the parser in ``api_project.ninja_api``
# keeps the form/multipart half working for these schemas, so the
# published request bodies keep all three media types.
def _request_body(
    component: str, *, required: bool = True, json_allof: bool = False
) -> dict[str, Any]:
    ref = {"schema": {"$ref": f"#/components/schemas/{component}"}}
    # Ninja deep-merges openapi_extra into its generated operation.
    # For the optional PATCH body it already emits the JSON entry
    # (allOf-wrapped), so only the form/multipart entries are added.
    content: dict[str, Any] = {}
    if not json_allof:
        content["application/json"] = ref
    content["application/x-www-form-urlencoded"] = ref
    content["multipart/form-data"] = ref
    body: dict[str, Any] = {"content": content}
    if required:
        body["required"] = True
    return {"requestBody": body}


_USER_EXISTS_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "email",
            "schema": {
                "oneOf": [
                    {"type": "string", "format": "email", "default": ""},
                    {"type": "string", "maxLength": 0},
                ]
            },
        },
        {
            "in": "query",
            "name": "username",
            "schema": {"type": "string", "default": ""},
        },
    ]
}


def _user(request: HttpRequest) -> CustomUser:
    return cast(CustomUser, request_user(request))


def _is_html(request: HttpRequest) -> bool:
    content_type = (getattr(request, "content_type", "") or "").lower()
    return (
        "multipart/form-data" in content_type
        or "application/x-www-form-urlencoded" in content_type
    )


class _ViewerRequest:
    """The real request with ``user`` swapped for the serializer viewer."""

    def __init__(self, request: HttpRequest, user: Any) -> None:
        self._request = request
        self.user = user

    def __getattr__(self, name: str) -> Any:
        return getattr(self._request, name)


def _me(
    user: CustomUser,
    request: HttpRequest,
    *,
    viewer: Any,
    with_request: bool,
) -> UserMe:
    # Login serialized the user with no serializer context at all:
    # media URLs fall back to SITE_API_URL and pinned novels see an
    # anonymous viewer. Every other operation passed the request.
    context: dict[str, Any] | None = (
        {"request": _ViewerRequest(request, viewer)} if with_request else None
    )
    pic = user.profile_pic
    banner = user.banner

    social_links = None
    if isinstance(user.social_links, dict):
        links = {
            key: user.social_links[key]
            for key in SOCIAL_LINK_KEYS
            if user.social_links.get(key) is not None
        }
        social_links = SocialLinks(**links)

    privacy_settings = None
    if isinstance(user.privacy_settings, dict):
        sections = {
            section: PrivacyLevelEnum(value)
            for section, value in user.privacy_settings.items()
            if section in PrivacySettings.model_fields
            and value in ("public", "friends", "private")
        }
        privacy_settings = PrivacySettings(**sections)

    read_count, not_read_yet = chapters_counts(user)
    pinned = NovelSerializer(
        pinned_novel_list(user, viewer if with_request else None),
        many=True,
        context=context or {},
    ).data

    stored_languages = user.preferred_languages
    return UserMe(
        id=user.id,
        username=user.username,
        email=user.email,
        profile_pic=absolute_media_url(pic.url if pic else None, context),
        banner=absolute_media_url(banner.url if banner else None, context),
        bio=user.bio,
        social_links=social_links,
        privacy_settings=privacy_settings,
        date_joined=user.date_joined,
        last_login=user.last_login,
        chapters_read_count=read_count,
        chapters_not_read_yet_count=not_read_yet,
        preferred_ui_language=user.preferred_ui_language,
        preferred_languages=(
            stored_languages if isinstance(stored_languages, list) else None
        ),
        language_filter_enabled=user.language_filter_enabled,
        discoverable=user.discoverable,
        show_r18=ShowR18Enum(user.show_r18),
        pinned_novels=list(pinned),
    )


@router.post(
    "auth/register/",
    response={201: AuthTokenUser},
    operation_id="auth_register_create",
    url_name="register",
    tags=["auth"],
    auth=OptionalAuth(),
    throttle=ScopedAnonRateThrottle("register"),
    exclude_unset=True,
    openapi_extra=_request_body("RegisterRequest"),
)
def register(
    request: HttpRequest, payload: RegisterRequest
) -> tuple[int, AuthTokenUser]:
    user, token_key = register_user(payload, html=_is_html(request))
    viewer = request_user(request)
    return 201, AuthTokenUser(
        token=token_key,
        user=_me(user, request, viewer=viewer, with_request=True),
    )


@router.post(
    "auth/login/",
    response={200: AuthTokenUser},
    operation_id="auth_login_create",
    url_name="login",
    tags=["auth"],
    auth=OptionalAuth(),
    throttle=ScopedAnonRateThrottle("login"),
    exclude_unset=True,
    openapi_extra=_request_body("LoginRequest"),
)
def login(request: HttpRequest, payload: LoginRequest) -> tuple[int, AuthTokenUser]:
    user, token_key = login_user(payload)
    return 200, AuthTokenUser(
        token=token_key,
        user=_me(user, request, viewer=None, with_request=False),
    )


@router.post(
    "auth/logout/",
    response={204: None},
    operation_id="auth_logout_create",
    url_name="logout",
    tags=["auth"],
)
def logout(request: HttpRequest) -> tuple[int, None]:
    logout_user(_user(request))
    return 204, None


@router.get(
    "auth/profile/",
    response=UserMe,
    operation_id="auth_profile_retrieve",
    url_name="user_profile",
    tags=["auth"],
    exclude_unset=True,
)
def profile_retrieve(request: HttpRequest) -> UserMe:
    user = _user(request)
    return _me(user, request, viewer=user, with_request=True)


@router.put(
    "auth/profile/",
    response=UserMe,
    operation_id="auth_profile_update",
    url_name="user_profile",
    tags=["auth"],
    exclude_unset=True,
    openapi_extra=_request_body("UserMeRequest"),
)
def profile_update(request: HttpRequest, payload: UserMeRequest) -> UserMe:
    user = _user(request)
    updated = update_profile(user, payload, partial=False, html=_is_html(request))
    return _me(updated, request, viewer=updated, with_request=True)


@router.patch(
    "auth/profile/",
    response=UserMe,
    operation_id="auth_profile_partial_update",
    url_name="user_profile",
    tags=["auth"],
    exclude_unset=True,
    openapi_extra=_request_body(
        "PatchedUserMeRequest", required=False, json_allof=True
    ),
)
def profile_partial_update(
    request: HttpRequest,
    payload: Annotated[
        PatchedUserMeRequest,
        Body(default_factory=PatchedUserMeRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> UserMe:
    user = _user(request)
    updated = update_profile(user, payload, partial=True, html=_is_html(request))
    return _me(updated, request, viewer=updated, with_request=True)


@router.post(
    "auth/change-password/",
    response={200: AuthToken},
    operation_id="auth_change_password_create",
    url_name="change_password",
    tags=["auth"],
    openapi_extra=_request_body("ChangePasswordRequest"),
)
def change_password_view(
    request: HttpRequest, payload: ChangePasswordRequest
) -> tuple[int, AuthToken]:
    token_key = change_password(_user(request), payload)
    return 200, AuthToken(token=token_key)


@router.post(
    "auth/forgot-password/",
    response={204: None},
    operation_id="auth_forgot_password_create",
    url_name="forgot_password",
    tags=["auth"],
    auth=OptionalAuth(),
    throttle=ScopedAnonRateThrottle("password_reset"),
    openapi_extra=_request_body("ForgotPasswordRequest"),
)
def forgot_password_view(
    request: HttpRequest, payload: ForgotPasswordRequest
) -> tuple[int, None]:
    forgot_password(payload)
    return 204, None


@router.post(
    "auth/reset-password/",
    response={204: None},
    operation_id="auth_reset_password_create",
    url_name="reset_password",
    tags=["auth"],
    auth=OptionalAuth(),
    throttle=ScopedAnonRateThrottle("password_reset"),
    openapi_extra=_request_body("ResetPasswordRequest"),
)
def reset_password_view(
    request: HttpRequest, payload: ResetPasswordRequest
) -> tuple[int, None]:
    reset_password(payload)
    return 204, None


@router.get(
    "auth/user-exists/",
    response=UserExists,
    operation_id="auth_user_exists_retrieve",
    url_name="user_exists",
    tags=["auth"],
    auth=OptionalAuth(),
    throttle=ScopedAnonRateThrottle("user_exists"),
    openapi_extra=_USER_EXISTS_PARAMETERS,
)
def user_exists_view(request: HttpRequest) -> UserExists:
    # Mirrors ``UserExistsQuerySerializer``: trimmed strings, blank is
    # allowed (and simply matches nothing), a non-blank email must
    # validate. Repeated parameters: the last value wins.
    username = request.GET.get("username", "").strip()
    email = request.GET.get("email", "").strip()
    if email:
        try:
            validate_email(email)
        except DjangoValidationError:
            raise DrfValidationError(
                {"email": ["Enter a valid email address."]}
            ) from None
    return UserExists(**user_exists(username, email))
