"""Language detection for the `language` check: lingua, restricted to our languages.

`lingua-language-detector` is used here and by the triage script, never in the
crawl path and never in a background pass: one detector over the 20 languages of
`shared_constants.json` (built from those only, so a body cannot be read as a language the
catalogue does not carry), one call per sampled body.

Imported lazily: the package is pinned in `pyproject.toml`/`uv.lock` and installed in the
API image, but a checkout without it must still run every other check — the `language` check
is then `n/a` with the reason, not an ImportError.
"""

import logging
from typing import Any, cast

from lncrawler_api.languages import SUPPORTED_LANGUAGES

logger = logging.getLogger(__name__)

_detector: Any = None
_unavailable = ""


def _strip_tags(text: str) -> str:
    """The text lingua reads: the fingerprint normalizer, tags and digits removed."""
    from lncrawl.core.fingerprint import normalize

    return normalize(text)


def detector() -> Any:
    """The shared detector, built on first use over the catalogue's languages."""
    global _detector, _unavailable
    if _detector is not None or _unavailable:
        return _detector
    try:
        from lingua import Language, LanguageDetectorBuilder
    except (
        ImportError
    ):  # pragma: no cover - the image ships it, a bare checkout may not
        _unavailable = "lingua-language-detector is not installed"
        return None
    supported = set(SUPPORTED_LANGUAGES)
    languages = [
        language
        for language in Language.all()
        if language.iso_code_639_1 and language.iso_code_639_1.name.lower() in supported  # ty: ignore[redundant-condition]  # lingua may return None here at runtime (stub says always truthy)
    ]
    missing = supported - {
        language.iso_code_639_1.name.lower() for language in languages
    }
    if (
        missing
    ):  # pragma: no cover - every code of shared_constants is a lingua language today
        logger.warning(
            "lingua does not know %s; they cannot be verified", sorted(missing)
        )
    # Low-accuracy mode costs ~3 MiB less and nothing in accuracy on chapter bodies (it only
    # degrades texts under ~120 characters). Never preload the models: that loads all 75.
    _detector = (
        LanguageDetectorBuilder.from_languages(*languages)
        .with_low_accuracy_mode()
        .build()
    )
    return _detector


def unavailable() -> str:
    """Why detection is not available, or '' when it is."""
    detector()
    return _unavailable


def detect(body: str) -> str | None:
    """The ISO 639-1 code lingua reads in one body, or None when it cannot say."""
    detector_ = detector()
    if detector_ is None:
        return None
    language = detector_.detect_language_of(_strip_tags(body))
    if language is None or not language.iso_code_639_1:
        return None
    return cast(str, language.iso_code_639_1.name.lower())
