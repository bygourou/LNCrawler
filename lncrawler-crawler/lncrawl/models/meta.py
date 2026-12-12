from typing import Any

from .base import Model
from .novel import Novel
from .session import Session


class MetaInfo(Model):
    def __init__(
        self,
        novel: Novel | None = None,
        session: Session | None = None,
        **kwargs: Any,
    ) -> None:
        self.novel = novel
        self.session = session
        self.update(kwargs)
