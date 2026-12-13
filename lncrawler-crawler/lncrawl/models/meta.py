from typing import Any

from lncrawl.models.base import Model
from lncrawl.models.novel import Novel
from lncrawl.models.session import Session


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
