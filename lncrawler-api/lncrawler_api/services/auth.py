"""Account flows behind the auth operations (ported from ``auth_app``).

The validation helpers replay the DRF serializers' pipeline -- field
coercion, blank/null checks, validators (regex, max-length, format,
unique) collected per field, ``validate_<field>`` hooks, then
object-level password validation -- raising DRF ``ValidationError``
bodies the shared Ninja handler renders exactly as DRF did. ``html``
marks form/multipart input, whose field access differs from JSON in
exactly the places DRF's HTML-input handling did (dotted nested keys,
checkbox booleans on full updates, empty file fields clearing images);
the parser in ``api_project.ninja_api`` rebuilds that shape before the
payload reaches the schemas.
"""

import logging
import re
import secrets
from typing import Any

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, F, IntegerField, OuterRef, Prefetch, Subquery, Sum
from django.forms import ImageField as DjangoImageField
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.exceptions import ValidationError as DrfValidationError

from auth_app.models import (
    PRIVACY_CHOICES,
    PRIVACY_SECTIONS,
    CustomUser,
    PasswordResetToken,
)
from lncrawler_api.languages import (
    is_supported_language,
    normalize_language,
    parse_languages,
)
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.sources_models import NovelFromSource
from lncrawler_api.models.users_models import (
    NovelBookmark,
    ProfilePinnedNovel,
    ReadingHistory,
)
from lncrawler_api.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    PatchedUserMeRequest,
    PrivacySettingsRequest,
    RegisterRequest,
    ResetPasswordRequest,
    ShowR18Enum,
    SocialLinksRequest,
    UserMeRequest,
)
from lncrawler_api.utils.query_helpers import exclude_adult, novel_queryset
from lncrawler_api.utils.social_links import SOCIAL_LINK_KEYS

logger = logging.getLogger(__name__)
User = get_user_model()

_USERNAME_RE = re.compile(r"^[\w.@+-]+$")
_USERNAME_MESSAGE = (
    "Enter a valid username. This value may contain only letters, "
    "numbers, and @/./+/-/_ characters."
)
_NOT_A_FILE = "The submitted data was not a file. Check the encoding type on the form."
_TRUE_VALUES = {True, "t", "true", "yes", "y", "on", "1"}
_FALSE_VALUES = {False, "f", "false", "no", "n", "off", "0"}

# DRF's ImageField defers to Django's forms ImageField with its own
# ``invalid_image`` translation; mirror that so dimension and
# extension failures carry DRF's texts.
_django_image_field = DjangoImageField()
_django_image_field.error_messages = {
    "invalid_image": (
        "Upload a valid image. The file you uploaded was either not "
        "an image or a corrupted image."
    )
}


def _char(
    value: Any,
    *,
    allow_blank: bool = False,
    allow_null: bool = False,
    invalid_message: str = "Not a valid string.",
) -> tuple[Any, list[str]]:
    """DRF ``CharField`` empty checks, coercion and prohibit validators.

    Every DRF ``CharField`` carries ``ProhibitNullCharactersValidator``
    and ``ProhibitSurrogateCharactersValidator`` after its other
    validators; callers merge those messages after their own field
    validators (max-length, format, ...) the way DRF collected them.
    ``EmailField`` overrides the invalid-type message, hence
    ``invalid_message``.
    """
    if value is None:
        if allow_null:
            return None, []
        return None, ["This field may not be null."]
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None, [invalid_message]
    text = str(value).strip()
    if text == "" and not allow_blank:
        return None, ["This field may not be blank."]
    return text, _prohibit_errors(text)


def _prohibit_errors(text: str) -> list[str]:
    """DRF's null-character and surrogate-character validators, in order."""
    errors: list[str] = []
    if "\x00" in text:
        errors.append("Null characters are not allowed.")
    for char in text:
        if 0xD800 <= ord(char) <= 0xDFFF:
            errors.append(f"Surrogate characters are not allowed: U+{ord(char):X}.")
            break
    return errors


def _unique_lookup_safe(value: str) -> bool:
    # Postgres text cannot store (or be queried with) NUL bytes or lone
    # surrogates, so such a value cannot belong to an existing row:
    # uniqueness passes without querying (DRF's validator query would
    # itself blow up on the database driver).
    return not _prohibit_errors(value)


def _max_length(value: str, max_length: int) -> list[str]:
    if len(value) > max_length:
        return [f"Ensure this field has no more than {max_length} characters."]
    return []


def _username_errors(
    value: str, *, exclude_pk: Any = None, unique: bool = True
) -> list[str]:
    errors: list[str] = []
    if not _USERNAME_RE.match(value):
        errors.append(_USERNAME_MESSAGE)
    errors.extend(_max_length(value, 150))
    if (
        unique
        and _unique_lookup_safe(value)
        and User.objects.filter(username=value).exclude(pk=exclude_pk).exists()
    ):
        errors.append("A user with that username already exists.")
    return errors


def _email_errors(
    value: str,
    *,
    max_length: int | None = 254,
    exclude_pk: Any = None,
    unique: bool = True,
) -> list[str]:
    errors: list[str] = []
    if max_length is not None:
        errors.extend(_max_length(value, max_length))
    try:
        validate_email(value)
    except DjangoValidationError:
        errors.append("Enter a valid email address.")
    if (
        unique
        and _unique_lookup_safe(value)
        and User.objects.filter(email=value).exclude(pk=exclude_pk).exists()
    ):
        errors.append("user with this email already exists.")
    return errors


def _password_errors(password: str, user: Any) -> list[str]:
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        return list(exc.messages)
    return []


def _validate_image(value: Any, *, html: bool) -> tuple[Any, list[str]]:
    if value is None:
        return None, []
    if html and value == "":
        # HTML form no-file representation: with allow_null, clears.
        return None, []
    if isinstance(value, str) or not hasattr(value, "read"):
        return None, [_NOT_A_FILE]
    try:
        _django_image_field.clean(value)
    except DjangoValidationError as exc:
        return None, list(exc.messages)
    return value, []


def _bool(value: Any) -> tuple[Any, list[str]]:
    if value is None:
        return None, ["This field may not be null."]
    lowered = value.lower() if isinstance(value, str) else value
    try:
        if lowered in _TRUE_VALUES:
            return True, []
        if lowered in _FALSE_VALUES:
            return False, []
    except TypeError:
        pass
    return None, ["Must be a valid boolean."]


def _choice(value: Any, choices: list[str] | tuple[str, ...]) -> tuple[Any, list[str]]:
    if value is None:
        return None, ["This field may not be null."]
    text = str(value)
    if text in choices:
        return text, []
    return None, [f'"{text}" is not a valid choice.']


def _dict_expected(value: Any) -> dict[str, list[str]]:
    return {
        "non_field_errors": [
            f"Invalid data. Expected a dictionary, but got {type(value).__name__}."
        ]
    }


def _social_links(value: Any, *, html: bool) -> tuple[Any, Any]:
    """Returns ``(cleaned, errors)``; errors is a list or nested dict."""
    if html and not isinstance(value, dict):
        # HTML input only reaches a nested serializer through dotted
        # keys; a plain field (even a JSON string) is ignored by DRF.
        return _SKIP, []
    if value is None:
        return {}, []
    if not isinstance(value, dict):
        return None, _dict_expected(value)
    for key in value:
        if key not in SOCIAL_LINK_KEYS:
            return None, [f"Unknown social link '{key}'."]
    cleaned: dict[str, Any] = {}
    nested_errors: dict[str, list[str]] = {}
    for key, item in value.items():
        text, errors = _char(item, allow_blank=True, allow_null=True)
        if text is not None and len(text) > 100:
            # DRF's CharField validators run max-length before the
            # prohibit-null/surrogate ones ``_char`` collected.
            errors = ["Ensure this field has no more than 100 characters."] + errors
        if errors:
            nested_errors[key] = errors
        else:
            cleaned[key] = text
    if nested_errors:
        return None, nested_errors
    # The old ``validate_social_links`` hook: empty values drop out.
    return {k: v for k, v in cleaned.items() if v not in (None, "")}, []


def _privacy_settings(value: Any, *, html: bool) -> tuple[Any, Any]:
    if html and not isinstance(value, dict):
        return _SKIP, []
    if value is None:
        return {}, []
    if not isinstance(value, dict):
        return None, _dict_expected(value)
    for key in value:
        if key not in PRIVACY_SECTIONS:
            return None, [f"Unknown privacy section '{key}'."]
    if html:
        # DRF's HTML ``get_value`` turns a blank choice field into the
        # empty sentinel, so the subfield is skipped, not invalid.
        value = {key: item for key, item in value.items() if item != ""}
    cleaned: dict[str, Any] = {}
    nested_errors: dict[str, list[str]] = {}
    for key, item in value.items():
        choice, errors = _choice(item, PRIVACY_CHOICES)
        if errors:
            nested_errors[key] = errors
        else:
            cleaned[key] = choice
    if nested_errors:
        return None, nested_errors
    return cleaned, []


def _preferred_languages(value: Any, *, html: bool) -> tuple[Any, Any]:
    if value is None:
        return [], []
    if html:
        items = [value] if isinstance(value, str) else list(value)
    elif isinstance(value, (str, dict)) or not hasattr(value, "__iter__"):
        return None, [
            f'Expected a list of items but got type "{type(value).__name__}".'
        ]
    else:
        items = list(value)
    cleaned: list[str] = []
    nested_errors: dict[str, list[str]] = {}
    for index, item in enumerate(items):
        text, errors = _char(item)
        if errors:
            nested_errors[str(index)] = errors
        else:
            cleaned.append(text)
    if nested_errors:
        return None, nested_errors
    codes = parse_languages(cleaned)
    if not codes and cleaned:
        return None, ["Provide at least one supported language code."]
    return codes, []


class _SkipType:
    pass


_SKIP = _SkipType()


def register_user(payload: RegisterRequest, *, html: bool) -> tuple[CustomUser, str]:
    """Create the account and its token (DRF ``RegisterSerializer``)."""
    errors: dict[str, Any] = {}
    cleaned: dict[str, Any] = {}

    username, errs = _char(payload.username)
    if username is not None:
        errs = _username_errors(username) + errs
    if errs:
        errors["username"] = errs
    else:
        cleaned["username"] = username

    for field in ("password", "password2"):
        text, errs = _char(getattr(payload, field))
        if errs:
            errors[field] = errs
        else:
            cleaned[field] = text

    email, errs = _char(payload.email, invalid_message="Enter a valid email address.")
    if email is not None:
        errs = _email_errors(email) + errs
    if errs:
        errors["email"] = errs
    else:
        cleaned["email"] = email

    if "profile_pic" in payload.model_fields_set:
        pic, errs = _validate_image(payload.profile_pic, html=html)
        if errs:
            errors["profile_pic"] = errs
        else:
            cleaned["profile_pic"] = pic

    if errors:
        raise DrfValidationError(errors)

    # The similarity validator compares against the would-be account.
    candidate = User(username=cleaned["username"], email=cleaned["email"])
    pw_errors = _password_errors(cleaned["password"], candidate)
    if pw_errors:
        raise DrfValidationError(pw_errors)
    if cleaned["password"] != cleaned["password2"]:
        raise DrfValidationError({"password": ["Password fields didn't match."]})

    create_kwargs = {k: v for k, v in cleaned.items() if k != "password2"}
    user = User.objects.create_user(**create_kwargs)  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
    token, _created = Token.objects.get_or_create(user=user)
    return user, token.key


def login_user(payload: LoginRequest) -> tuple[CustomUser, str]:
    """Authenticate and return the user's token (DRF ``LoginView``)."""
    errors: dict[str, Any] = {}
    cleaned: dict[str, Any] = {}
    for field in ("username", "password"):
        text, errs = _char(getattr(payload, field))
        if errs:
            errors[field] = errs
        else:
            cleaned[field] = text
    if errors:
        raise DrfValidationError(errors)

    user = authenticate(username=cleaned["username"], password=cleaned["password"])
    if user is None:
        raise AuthenticationFailed("Invalid Credentials")
    token, _created = Token.objects.get_or_create(user=user)
    return user, token.key  # ty: ignore[invalid-explicit-return] -- AUTH_USER_MODEL resolves to CustomUser under django-stubs (mypy); ty sees AbstractBaseUser


def logout_user(user: CustomUser) -> None:
    auth_token = getattr(user, "auth_token", None)
    if auth_token is not None:
        auth_token.delete()


def change_password(user: CustomUser, payload: ChangePasswordRequest) -> str:
    """Rotate the password and every token (DRF ``ChangePasswordView``)."""
    errors: dict[str, Any] = {}
    cleaned: dict[str, Any] = {}

    old, errs = _char(payload.old_password)
    if not errs and not user.check_password(old):
        errs = ["Old password is incorrect."]
    if errs:
        errors["old_password"] = errs
    else:
        cleaned["old_password"] = old

    for field in ("new_password", "new_password2"):
        text, errs = _char(getattr(payload, field))
        if errs:
            errors[field] = errs
        else:
            cleaned[field] = text

    if errors:
        raise DrfValidationError(errors)

    pw_errors = _password_errors(cleaned["new_password"], user)
    if pw_errors:
        raise DrfValidationError(pw_errors)
    if cleaned["new_password"] != cleaned["new_password2"]:
        raise DrfValidationError(
            {"new_password": ["New password fields didn't match."]}
        )

    user.set_password(cleaned["new_password"])
    user.save()
    Token.objects.filter(user=user).delete()
    return Token.objects.create(user=user).key


def send_password_reset_email(user: CustomUser, reset_token: str) -> bool:
    reset_url = f"{settings.SITE_URL}/reset-password?token={reset_token}"
    subject = "Password Reset Request - LN Crawler"

    text_content = f"""
    Password Reset Request

    Hello {user.username},

    You have requested to reset your password. Copy and paste this URL into your browser to reset your password:

    {reset_url}

    This link will expire in 24 hours.

    If you didn't request this password reset, please ignore this email.

    Best regards,
    LN Crawler Team
    """

    html_content = f"""
    <html>
    <body>
        <h2>Password Reset Request</h2>
        <p>Hello {user.username},</p>
        <p>You have requested to reset your password. Click the link below to reset your password:</p>
        <p><a href="{reset_url}" style="background-color: #4CAF50; color: white; padding: 14px 25px; text-decoration: none; border-radius: 4px;">Reset Password</a></p>
        <p>If the button doesn't work, copy and paste this URL into your browser:</p>
        <p>{reset_url}</p>
        <p>This link will expire in 24 hours.</p>
        <p>If you didn't request this password reset, please ignore this email.</p>
        <br>
        <p>Best regards,<br>LN Crawler Team</p>
    </body>
    </html>
    """

    message = EmailMultiAlternatives(
        subject,
        text_content,
        f"{settings.EMAIL_SENDER_NAME} <{settings.DEFAULT_FROM_EMAIL}>",
        [user.email],
    )
    message.attach_alternative(html_content, "text/html")
    return message.send() > 0


def forgot_password(payload: ForgotPasswordRequest) -> None:
    """Email a reset link if the address is registered (always 204)."""
    email, errs = _char(payload.email, invalid_message="Enter a valid email address.")
    if email is not None:
        errs = _email_errors(email, max_length=None, unique=False) + errs
    if errs:
        raise DrfValidationError({"email": errs})
    user = User.objects.filter(email=email).first()
    if user:
        # Only one outstanding reset token per account: retire the
        # previous ones so an older (possibly leaked) link cannot be used.
        PasswordResetToken.objects.filter(user=user, used=False).update(used=True)
        raw_token = secrets.token_urlsafe(32)
        PasswordResetToken.objects.create(
            user=user, token=PasswordResetToken.hash_token(raw_token)
        )
        try:
            send_password_reset_email(user, raw_token)  # ty: ignore[invalid-argument-type] -- user is a CustomUser under django-stubs (mypy); ty sees AbstractBaseUser
        except Exception as e:  # noqa: BLE001 -- best-effort email; the endpoint must always answer generically
            logger.error(f"Error sending password reset email: {e}")


def reset_password(payload: ResetPasswordRequest) -> None:
    """Consume a reset token and set the new password."""
    errors: dict[str, Any] = {}
    cleaned: dict[str, Any] = {}
    for field in ("token", "new_password", "new_password2"):
        text, errs = _char(getattr(payload, field))
        if errs:
            errors[field] = errs
        else:
            cleaned[field] = text
    if errors:
        raise DrfValidationError(errors)

    # Resolve the token's user so the similarity validator has context.
    reset_token = PasswordResetToken.objects.filter(
        token=PasswordResetToken.hash_token(cleaned["token"])
    ).first()
    pw_errors = _password_errors(
        cleaned["new_password"],
        reset_token.user if reset_token else None,
    )
    if pw_errors:
        raise DrfValidationError(pw_errors)
    if cleaned["new_password"] != cleaned["new_password2"]:
        raise DrfValidationError({"new_password": ["Password fields didn't match."]})

    with transaction.atomic():
        reset_token = (
            PasswordResetToken.objects.select_for_update()
            .filter(token=PasswordResetToken.hash_token(cleaned["token"]))
            .first()
        )
        if reset_token is None or not reset_token.is_valid():
            raise DrfValidationError("Invalid or expired reset token.")
        user = reset_token.user
        user.set_password(cleaned["new_password"])
        user.save()
        # Burn every outstanding reset token for this account.
        PasswordResetToken.objects.filter(user=user).update(used=True)
        # Invalidate all existing auth tokens for security
        Token.objects.filter(user=user).delete()


def user_exists(username: str, email: str) -> dict[str, bool]:
    return {
        "username_exists": bool(username)
        and User.objects.filter(username=username).exists(),
        "email_exists": bool(email) and User.objects.filter(email=email).exists(),
    }


def update_profile(
    user: CustomUser,
    payload: UserMeRequest | PatchedUserMeRequest,
    *,
    partial: bool,
    html: bool,
) -> CustomUser:
    """Apply a ``me`` profile update (DRF ``UserSerializer`` checks)."""
    errors: dict[str, Any] = {}
    cleaned: dict[str, Any] = {}
    present = payload.model_fields_set

    def apply(field: str, value: Any, errs: Any) -> None:
        if errs:
            errors[field] = errs
        else:
            cleaned[field] = value

    if "username" in present:
        text, errs = _char(payload.username)
        if text is not None:
            errs = _username_errors(text, exclude_pk=user.pk) + errs
        apply("username", text, errs)

    if "email" in present:
        text, errs = _char(
            payload.email, invalid_message="Enter a valid email address."
        )
        if text is not None:
            errs = _email_errors(text, exclude_pk=user.pk) + errs
        apply("email", text, errs)

    for field in ("profile_pic", "banner"):
        if field in present:
            value, errs = _validate_image(getattr(payload, field), html=html)
            apply(field, value, errs)

    if "bio" in present:
        text, errs = _char(payload.bio, allow_blank=True)
        apply("bio", text, errs)

    if "social_links" in present:
        raw = payload.social_links
        if isinstance(raw, SocialLinksRequest):
            raw = raw.raw_value
        value, errs = _social_links(raw, html=html)
        if value is not _SKIP:
            apply("social_links", value, errs)

    if "privacy_settings" in present:
        raw_privacy = payload.privacy_settings
        if isinstance(raw_privacy, PrivacySettingsRequest):
            raw_privacy = raw_privacy.raw_value
        value, errs = _privacy_settings(raw_privacy, html=html)
        if value is not _SKIP:
            apply("privacy_settings", value, errs)

    if "preferred_ui_language" in present:
        text, errs = _char(payload.preferred_ui_language, allow_blank=True)
        if text is not None:
            # Max-length ran before the prohibit validators in DRF.
            errs = _max_length(text, 10) + errs
        if not errs and text != "":
            # Blank means "follow the browser" (DRF's
            # ``validate_preferred_ui_language`` returns "" for it);
            # only non-blank codes are normalized and checked. Null
            # never reaches here: the field has no ``allow_null``.
            code = normalize_language(text)
            if not is_supported_language(code):
                errs = ["Unsupported language code."]
            else:
                text = code
        apply("preferred_ui_language", text, errs)

    if "preferred_languages" in present:
        value, errs = _preferred_languages(payload.preferred_languages, html=html)
        apply("preferred_languages", value, errs)

    for field in ("language_filter_enabled", "discoverable"):
        if field in present:
            raw_bool = getattr(payload, field)
            if html and raw_bool == "":
                # DRF's HTML ``get_value``: a blank boolean is the
                # empty sentinel, so the field is skipped (retained)
                # -- unlike an absent boolean on a full HTML update,
                # which reads as False below.
                continue
            value, errs = _bool(raw_bool)
            apply(field, value, errs)
        elif html and not partial:
            # HTML checkboxes cannot represent "absent" on a full
            # update: DRF reads a missing boolean as False there.
            cleaned[field] = False

    if "show_r18" in present:
        # The schema validator already applied DRF's ChoiceField and
        # handed back the enum member; anything else is rechecked here.
        if html and payload.show_r18 == "":
            # HTML blank choice: DRF's ``get_value`` skips the field
            # (retained), while JSON "" is an invalid choice below.
            pass
        elif isinstance(payload.show_r18, ShowR18Enum):
            apply("show_r18", payload.show_r18.value, [])
        else:
            value, errs = _choice(payload.show_r18, ("yes", "no", "blur"))
            apply("show_r18", value, errs)

    if errors:
        raise DrfValidationError(errors)

    for field, value in cleaned.items():
        setattr(user, field, value)
    user.save()
    return user


def _available_chapters_of(novel_ids: Any) -> int:
    """Chapters with content over every source of ``novel_ids``."""
    total = NovelFromSource.objects.filter(novel__in=novel_ids).aggregate(
        total=Sum("available_chapters_count")
    )["total"]
    return int(total or 0)


def chapters_counts(user: CustomUser) -> tuple[int, int]:
    """(read, not-read-yet) chapter counts for the ``me`` payload.

    Same arithmetic as ``UserSerializer.get_chapters_read_count`` /
    ``get_chapters_not_read_yet_count`` but aggregated in two queries
    instead of one count per reading history.
    """
    bookmarked = NovelBookmark.objects.filter(user=user).values("novel")
    read = (
        ReadingHistory.objects.filter(
            user=user, novel__in=bookmarked, current_chapter__isnull=False
        )
        .annotate(last_chapter_id=F("current_chapter__chapter_id"))
        .annotate(
            read_count=Subquery(
                Chapter.objects.filter(
                    novel_from_source=OuterRef("source_id"),
                    has_content=True,
                    chapter_id__lte=OuterRef("last_chapter_id"),
                )
                .order_by()
                .values("novel_from_source")
                .annotate(c=Count("*"))
                .values("c")[:1],
                output_field=IntegerField(),
            )
        )
        .aggregate(total=Sum("read_count"))["total"]
        or 0
    )
    not_read_yet = max(0, _available_chapters_of(bookmarked) - int(read))
    return int(read), not_read_yet


def pinned_novel_list(user: CustomUser, viewer: Any) -> list[Any]:
    """The user's pinned novels, card-ready (DRF ``get_pinned_novels``)."""
    pinned = ProfilePinnedNovel.objects.filter(user=user)
    pinned = exclude_adult(pinned, viewer, "novel__")
    pinned = pinned.prefetch_related(
        Prefetch("novel", queryset=novel_queryset(user=viewer))
    ).order_by("position", "created_at")
    return [pin.novel for pin in pinned]
