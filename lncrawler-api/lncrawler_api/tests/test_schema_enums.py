"""Schema enums mirror the model choices they serialise.

The schemas hand-copy each choice list: drf-spectacular used to derive the
enum names and descriptions from the model ``choices`` (its
``ENUM_NAME_OVERRIDES`` and choice-description hooks are gone). This test
fails when a choice is added to a model without the schema enum following,
comparing the values in order and the ``* `value` - label`` bullets of the
enum docstring, which is the description the committed ``openapi.yaml`` shows.
"""

import inspect
from collections.abc import Sequence
from enum import Enum
from typing import Any

from django.db import models
from django.test import SimpleTestCase

from auth_app.models import PRIVACY_CHOICES, CustomUser
from lncrawler_api.models.comments_models import CommentVote
from lncrawler_api.models.downloader_models import Job
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.models.sources_models import NovelFromSource
from lncrawler_api.models.users_models import (
    Friendship,
    ReaderSettingsSlot,
    ReadingListCollaborator,
)
from lncrawler_api.schemas.auth import PrivacyLevelEnum, ShowR18Enum
from lncrawler_api.schemas.comments import VoteTypeEnum
from lncrawler_api.schemas.core import JobStatusEnum, JobTypeEnum
from lncrawler_api.schemas.friends import FriendshipStatusEnum
from lncrawler_api.schemas.library import SlotEnum
from lncrawler_api.schemas.reading_lists import ReadingListRoleEnum
from lncrawler_api.schemas.reviews import RatingEnum, ReviewReactionEnum
from lncrawler_api.schemas.sources import (
    NovelStatusEnum,
    TranslationTypeEnum,
    WorkTypeEnum,
)

# ActionEnum (accept/decline in friends.py) is not checked: no model has
# choices for it, it is a request verb only.


# PRIVACY_CHOICES is a bare list of values without labels: the schema's
# labels repeat the values, so they are compared against the values.
def _field_choices(model: type[models.Model], name: str) -> list[tuple[Any, Any]]:
    # Inline field choices (no *_CHOICES constant): the list the DB enforces.
    field = model._meta.get_field(name)
    choices = field.choices if isinstance(field, models.Field) else None
    if choices is None:
        raise AssertionError(f"{model.__name__}.{name} has no choices")
    return list(choices)


_PAIRS: list[tuple[type[Enum], Sequence[tuple[Any, Any]]]] = [
    (ReviewReactionEnum, ReviewReaction.REACTION_CHOICES),
    (RatingEnum, _field_choices(Review, "rating")),
    (ShowR18Enum, _field_choices(CustomUser, "show_r18")),
    (PrivacyLevelEnum, [(choice, choice) for choice in PRIVACY_CHOICES]),
    (WorkTypeEnum, NovelFromSource.WORK_TYPE_CHOICES),
    (TranslationTypeEnum, NovelFromSource.TRANSLATION_TYPE_CHOICES),
    (NovelStatusEnum, NovelFromSource.STATUS_CHOICES),
    (JobStatusEnum, Job.STATUS_CHOICES),
    (JobTypeEnum, Job.JOB_TYPE_CHOICES),
    (ReadingListRoleEnum, ReadingListCollaborator.ROLE_CHOICES),
    (VoteTypeEnum, CommentVote.VOTE_CHOICES),
    (FriendshipStatusEnum, Friendship.STATUS_CHOICES),
    (SlotEnum, ReaderSettingsSlot.SLOT_CHOICES),
]


def _description_bullets(enum_cls: type[Enum]) -> list[str]:
    doc = inspect.cleandoc(enum_cls.__doc__ or "")
    return [line for line in doc.splitlines() if line]


def _expected_bullets(choices: Sequence[tuple[Any, Any]]) -> list[str]:
    return [f"* `{value}` - {label}" for value, label in choices]


class SchemaEnumChoiceTests(SimpleTestCase):
    def test_enums_mirror_model_choices(self) -> None:
        for enum_cls, choices in _PAIRS:
            with self.subTest(enum=enum_cls.__name__):
                self.assertEqual(
                    [member.value for member in enum_cls],
                    [value for value, _label in choices],
                )
                self.assertEqual(
                    _description_bullets(enum_cls), _expected_bullets(choices)
                )
