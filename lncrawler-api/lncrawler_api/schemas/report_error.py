"""Pydantic schema for the browser error reporter (Django Ninja).

Reproduces the shape drf-spectacular generated for the schema-only
``ReportErrorInputSerializer`` it replaces: four optional strings, none
required. ``default_factory=str`` gives the runtime default without
emitting a ``default`` in the JSON schema, so the generated component
stays byte-identical.

The old view stringified whatever JSON value arrived for each field
(``str(payload.get(...))`` -- it never ran the serializer, because a
field named ``context`` shadowed ``Serializer.context``), so a
misshapen beacon still filed a stringified report instead of being
rejected. ``_stringified`` keeps that sink behaviour; truncation to
the old limits happens in the router, not as a validation error.
"""

from typing import Annotated, Any

from ninja import Field, Schema
from pydantic import BeforeValidator


def _stringified(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


class ReportErrorInputRequest(Schema):
    message: Annotated[str, BeforeValidator(_stringified)] = Field(default_factory=str)
    stack: Annotated[str, BeforeValidator(_stringified)] = Field(default_factory=str)
    url: Annotated[str, BeforeValidator(_stringified)] = Field(default_factory=str)
    context: Annotated[str, BeforeValidator(_stringified)] = Field(default_factory=str)
