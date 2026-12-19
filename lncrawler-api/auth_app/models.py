import hashlib
import secrets
from datetime import timedelta
from typing import Any, cast

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# Sections of a profile whose visibility is user-controlled.
PRIVACY_SECTIONS = [
    "library",
    "library_notes",
    "library_ratings",
    "reading_lists",
    "reviews",
    "comments",
    "stats",
    "reading_history",
    "friends",
]
PRIVACY_CHOICES = ["public", "friends", "private"]
DEFAULT_PRIVACY = {section: "private" for section in PRIVACY_SECTIONS}


class CustomUser(AbstractUser):
    email = models.EmailField(unique=True)
    profile_pic = models.ImageField(upload_to="profile_pics/", blank=True, null=True)
    banner = models.ImageField(upload_to="profile_banners/", blank=True, null=True)
    bio = models.TextField(blank=True, default="")
    # {mal: url, anilist: url, ...}; keys validated against SOCIAL_LINK_KEYS.
    social_links = models.JSONField(default=dict, blank=True)
    # {section: public|friends|private}; missing sections fall back to DEFAULT_PRIVACY.
    privacy_settings = models.JSONField(default=dict, blank=True)
    # Interface language; empty means "detect from the browser".
    preferred_ui_language = models.CharField(max_length=10, blank=True, default="")
    # Content languages whose novels the user wants to see on the home page.
    preferred_languages = models.JSONField(default=list, blank=True)
    # When False, the home page ignores preferred_languages and mixes everything.
    language_filter_enabled = models.BooleanField(default=True)
    # When False, the user never appears in the user-search results used for
    # finding friends/collaborators. Existing accounts stay discoverable.
    discoverable = models.BooleanField(default=True)
    # How adult (R18) content is shown to this user across the site:
    # 'no' hides it, 'yes' shows it normally, 'blur' shows it with blurred
    # covers. New accounts default to 'blur'; anonymous visitors fall back to 'no'.
    show_r18 = models.CharField(
        max_length=4,
        choices=[("yes", "Yes"), ("no", "No"), ("blur", "Blur")],
        default="blur",
    )

    def __str__(self) -> str:
        return self.username

    def visibility(self, section: str) -> str:
        """Effective visibility of a profile section for this user."""
        stored = (
            self.privacy_settings if isinstance(self.privacy_settings, dict) else {}
        )
        value = stored.get(section)
        if value in PRIVACY_CHOICES:
            return cast(str, value)
        return DEFAULT_PRIVACY.get(section, "private")


class PasswordResetToken(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE)
    # Only the sha256 of the emailed raw token is stored, so a DB leak cannot
    # be turned into a usable reset link.
    token = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    used = models.BooleanField(default=False)

    def __str__(self) -> str:
        return f"Reset token for {self.user.username}"

    @staticmethod
    def hash_token(raw_token: str) -> str:
        return hashlib.sha256(raw_token.encode()).hexdigest()

    def is_valid(self) -> bool:
        return not self.used and self.created_at > timezone.now() - timedelta(hours=24)


class ApiToken(models.Model):
    """Key for the ``Authorization: Token <key>`` header.

    Points at the ``authtoken_token`` table left by the removed
    ``rest_framework.authtoken`` app, so existing keys keep working. Migration
    0014_apitoken adopts that table: it neither creates nor copies it.
    """

    key = models.CharField(_("Key"), max_length=40, primary_key=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        related_name="auth_token",
        on_delete=models.CASCADE,
        verbose_name=_("User"),
    )
    created = models.DateTimeField(_("Created"), auto_now_add=True)

    class Meta:
        db_table = "authtoken_token"
        verbose_name = _("Token")
        verbose_name_plural = _("Tokens")

    def __str__(self) -> str:
        return self.key

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Generate the key on first save; force INSERT for new tokens.

        Same behaviour as DRF's ``authtoken.Token.save``: a new instance can
        never overwrite an existing key.
        """
        if not self.key:
            self.key = self.generate_key()
            # For new objects, force INSERT to prevent overwriting existing tokens
            if self._state.adding:
                kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    @classmethod
    def generate_key(cls) -> str:
        return secrets.token_hex(20)
