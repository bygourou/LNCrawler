"""The v3 crawl record: the typed contract of ``meta.json``.

A record is what a crawl produces and what the import reads. It is versioned
(``record_version = 3``; a file without it is a v2 ``meta.json``) and validated in the
crawler before it is written and again at import, so the two sides cannot drift:
the crawler's ``Novel``/``Chapter`` objects accept any kwarg silently
(``lncrawl/models/base.py``), which is exactly how a field used to disappear.

This module is Django-free on purpose — it lives on the crawler side so a crawl can
validate the record without importing the API. The API's single entry point is
``read_record(meta)`` in ``lncrawler_api/services/record.py``.

Field notes that the DB schema (``lncrawl-api/.../migrations``) decides:
- ``number_source`` and ``kind`` are words here and SMALLINT codes in the DB; the importer
  maps them.
- ``fingerprint`` is the unsigned 64-bit simhash; the DB column is a signed BIGINT,
  so the importer folds it with ``fingerprint.to_signed``.
- **Writing the file:** ``Record.model_dump_json()``. ``Decimal`` and ``datetime`` then
  serialize as strings, which is what the importer validates back; ``json.dumps(
  record.model_dump())`` raises ``TypeError`` on a ``Decimal``, so the crawler's
  ``save_metadata`` must use ``model_dump_json``.
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

RECORD_VERSION: Literal[3] = 3

# The values of NovelFromSource.STATUS_CHOICES (lncrawler_api/models/sources_models.py).
# The crawler's own Hiatus maps to 'On Hiatus' in the adapter.
STATUSES = ("Ongoing", "Completed", "Unknown", "On Hiatus", "Cancelled")


class RecordModel(BaseModel):
    """Base: unknown keys are refused, so a misspelt field is an error, not a silent drop."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_keys(cls, data: object) -> object:
        """Drop the retired `illustrators`/`extra` keys older v3 records may carry.

        Unknown-key refusal stays active for everything else.
        """
        if isinstance(data, dict) and ("illustrators" in data or "extra" in data):
            return {
                key: value
                for key, value in data.items()
                if key not in ("illustrators", "extra")
            }
        return data


class VolumeRecord(RecordModel):
    # The id the source gives a volume, which `ChapterRecord.volume` points at.
    # Both are None when the source has no volume model.
    id: int | None = None
    number: Decimal | None = None
    title: str = ""
    cover_url: str | None = None
    synopsis: str | None = None
    release_date: date | None = None
    isbn: str | None = None


class ChapterRecord(RecordModel):
    key: str = Field(min_length=1, max_length=500)
    # Absolute, as the DB column holds it: `key` drops the domain, so it cannot be rebuilt
    # from the key after a domain change.
    url: str
    title: str
    number: Decimal | None = None
    number_source: Literal["none", "parsed", "site"] = "none"
    kind: Literal["main", "side", "prologue", "epilogue", "illustration", "notice"] = (
        "main"
    )
    # The volume's id inside the source, as today's `chapter.volume` column holds it.
    volume: int | None = None
    number_in_volume: Decimal | None = None
    published_at: AwareDatetime | None = None
    locked: bool = False
    # The file (or json.7z member) holding the body; the importer copies it to body_ref.
    body_file: str | None = None
    word_count: int | None = Field(default=None, ge=0)
    # Unsigned simhash and its token count; both set for a complete body only.
    fingerprint: int | None = Field(default=None, ge=0, lt=2**64)
    norm_length: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _pairs(self) -> ChapterRecord:
        """The two halves read as one: a number with its source, a hash with its length."""
        if (self.number is None) != (self.number_source == "none"):
            raise ValueError("number and number_source must be set together")
        if (self.fingerprint is None) != (self.norm_length is None):
            raise ValueError("fingerprint and norm_length must be set together")
        return self


class NovelRecord(RecordModel):
    title: str
    url: str
    authors: list[str] = []
    synopsis: str | None = None
    cover_url: str | None = None
    language: str | None = None
    alternative_titles: list[str] = []
    # The crawler's Crawler.key: the site's identity, independent of its domain.
    # Non-empty: a crawler built outside the registry (`key` stays "") must not create an
    # `ExternalSource` under an empty key.
    source_key: str = Field(min_length=1)
    # Kept apart on purpose: genres is the subset of tags the site put in its
    # genre box; both are open tag-name lists (the importer unions them into tags).
    genres: list[str] = []
    tags: list[str] = []
    work_type: Literal[
        "web_novel", "light_novel", "published_novel", "fanfic", "unknown"
    ] = "unknown"
    translation_type: Literal["original", "fan_tl", "official_tl", "mtl", "unknown"] = (
        "unknown"
    )
    original_language: str | None = None
    original_status: str | None = None
    translation_status: str | None = None
    groups: list[str] = []
    # The people the source credits as editors (`editors` on the v2 crawler and the DB's own
    # M2M).
    editors: list[str] = []
    year: int | None = None
    source_rating: Decimal | None = None
    source_views: int | None = None
    age_rating: Literal["all", "r15", "r18"] | None = None
    novelupdates_url: str | None = None
    original_publisher: str | None = None
    english_publisher: str | None = None
    # What the source calls this release: "Light Novel", "Web Novel". Empty when it
    # says nothing — unlike `work_type`, which is a classification of the work itself.
    edition: str = ""
    # The DB's `NovelFromSource.source_version` (a bumped version rebuilds the TOC).
    source_version: int = 1

    @field_validator("original_status", "translation_status")
    @classmethod
    def _known_status(cls, value: str | None) -> str | None:
        if value is not None and value not in STATUSES:
            raise ValueError(f"unknown status {value!r}; expected one of {STATUSES}")
        return value


class CrawlRecord(RecordModel):
    # True when a request ended on 429/503 after its retries: the anomaly guard stands down.
    rate_limited: bool = False
    # True when this was the final write of the crawl: only then are the per-chapter success
    # values and `has_content` trustworthy (the v2 `session.completed`, sources_models.py:498).
    completed: bool = False


class Record(RecordModel):
    """One crawl's output: the novel, its volumes and chapters, and how the crawl went."""

    record_version: Literal[3] = RECORD_VERSION
    novel: NovelRecord
    volumes: list[VolumeRecord] = []
    chapters: list[ChapterRecord] = []
    crawl: CrawlRecord = CrawlRecord()
