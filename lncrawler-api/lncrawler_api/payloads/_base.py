"""Base of the payload classes: a plain-dict builder that replaces a DRF serializer's ``.data``.

A payload class has one ``get_<field>`` method per field it can emit and a ``profiles`` mapping of
the ordered fields each profile sends. ``build`` emits exactly the fields of the chosen profile, in
that order, so the output keeps the key order and the value types the serializer produced.
"""

from collections.abc import Iterable
from typing import Any, ClassVar, cast


class ProfiledPayload[M]:
    profiles: ClassVar[dict[str, list[str]]]
    default_profile: ClassVar[str]

    def __init__(
        self, *, profile: str | None = None, context: dict[str, Any] | None = None
    ) -> None:
        self.profile: str = profile or self.default_profile
        self.context: dict[str, Any] = context or {}
        if self.profile not in self.profiles:
            raise ValueError(
                f"{type(self).__name__}: unknown profile {self.profile!r}; "
                f"expected one of {sorted(self.profiles)}"
            )
        self._children: dict[Any, Any] = {}

    def build(self, obj: M) -> dict[str, Any]:
        return {
            name: getattr(self, f"get_{name}")(obj)
            for name in self.profiles[self.profile]
        }

    def build_many(self, objs: Iterable[M]) -> list[dict[str, Any]]:
        # One instance for the whole list, so its nested payloads are built once.
        return [self.build(obj) for obj in objs]

    def child[P: ProfiledPayload[Any]](self, cls: type[P], **kwargs: Any) -> P:
        # Built once per parent instance and reused for every object of a list, with the parent's context.
        key = (cls, tuple(sorted(kwargs.items())))
        if key not in self._children:
            self._children[key] = cls(context=self.context, **kwargs)
        return cast(P, self._children[key])
