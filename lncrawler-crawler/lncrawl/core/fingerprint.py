"""Chapter fingerprints: a simhash over the normalized body.

Pure functions, used by three callers: the crawler (computes the fingerprint while it has the
body in memory), the importer (upserts it) and `verify` (near-duplicate
bodies). Nothing here touches the DB or the filesystem.

The shapes that matter downstream:
- ``fingerprint(body)`` returns ``(simhash, norm_length)`` in **unsigned** 64-bit form, or
  ``None`` for a body under ``MIN_TOKENS`` tokens (the hash is too noisy to match on).
- the DB column is a signed ``BIGINT``, so ``to_signed`` / ``from_signed`` fold and unfold it
  (and ``near_duplicate`` compares unsigned values).
- the tokenizer decides per chapter, not per language: shingles (multiplicity kept,
  weight 1) whose width is per script -- word 3-grams for Latin/Cyrillic/Arabic/spaced
  Hangul (Vietnamese measured with them: hardest novel 29.5 bits at word 3, so word 4 is
  not needed), character 3-grams for Han, character 4-grams for kana-heavy Japanese,
  character 7-grams for Thai/Lao/Khmer (no sample in the dev library; midpoint of the
  specified 6-8 range, unmeasured). That is what keeps mixed and MTL text comparable.

The prune helpers' ``normalize_body``/``tokenize_body`` are deliberately not reused: they cap
at 4000 words and drop short samples, which would make two chapters of different lengths
unmergeable.
"""

import re
import unicodedata
from typing import Any

import numpy as np
import xxhash

# A body shorter than this many shingles gets no fingerprint. `norm_length` is the
# shingle count, so the floor is counted in shingles too.
MIN_TOKENS = 200
# Two fingerprints are the same text when they differ in at most this many bits. One value
# for every script, derived from the post-fix negatives measured on the dev library
# (stratified samples of up to 60 chapters per novel, 7 novels: Latin/Cyrillic/Vietnamese/
# Han/kana): the smallest pooled negative distance was 15 bits (20,256 pairs, same-novel
# and different-novel), so no measured negative falls at <= t+2 for any t <= 12; and
# P(Bin(64, 1/2) <= 8) = 2.781e-10, times the largest measured pair 4707^2 = 22,155,849
# gives 0.0062 <= 0.01, while t = 9 gives 1.771e-9 * 22,155,849 = 0.0392 > 0.01. Hence 8
# is the largest t satisfying both bounds. Perturbed positives (footer, ads, a dropped
# paragraph, mangled quotes) recall 386/400 = 96.5 % at t = 8, so 64 bits stays.
NEAR_DUPLICATE_BITS = 8
# ... and their shingle counts are within this share of the longer one (widened from
# 0.10 to cover wrapped copies).
LENGTH_TOLERANCE = 0.20
# The crawler's own placeholder for a body it could not download (downloader.py).
FAIL_MESSAGE = "Failed to download chapter body"
# At least this share of a chapter's letters in a spaceless script switches to character
# shingles of that script's width.
SCRIPT_SHARE = 0.30
# The simhash counts this many shingles' bits at a time (bounded memory, see `_simhash`).
_SIMHASH_BLOCK = 4096
# Polynomial multiplier for combining a shingle window's element hashes, and the location
# of the splitmix-style finaliser in `_shingle_hashes`.
_MIX_K = np.uint64(0x9E3779B97F4A7C15)
_MIX_A = np.uint64(0xBF58476D1CE4E5B9)
_MIX_B = np.uint64(0x94D049BB133111EB)

_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize(body: str | None) -> str:
    """The text the hash is taken over: no tags, no placeholder, letters and spaces only."""
    text = _TAG_RE.sub(" ", str(body or "")).replace(FAIL_MESSAGE, " ")
    text = unicodedata.normalize("NFKC", text).lower()
    # NFKC first (so Vietnamese stays precomposed), then drop punctuation/symbols/digits
    # and every non-spacing mark: Arabic tashkeel and stray combining marks must not
    # change the hash of the same text written without them.
    kept = [
        char
        for char in text
        if unicodedata.category(char)[0] not in ("P", "S", "N")
        and unicodedata.category(char) != "Mn"
    ]
    return _WHITESPACE_RE.sub(" ", "".join(kept)).strip()


def _script_width(text: str) -> tuple[bool, int]:
    """The shingle width for this normalized text: ``(is_character, n)``.

    Decided per chapter from the letters in it: the largest spaceless-script share at or
    above ``SCRIPT_SHARE`` wins (Han character 3-grams, kana character 4-grams,
    Thai/Lao/Khmer character 7-grams), everything else -- Latin, Cyrillic, Arabic,
    spaced Hangul, Vietnamese included -- is word shingles. Only letters count on both
    sides: a Thai chapter carries combining marks that are not letters, and counting them
    inflates the share by ~40 %.
    """
    letters = han = kana = thai = 0
    for char in text:
        if not char.isalpha():
            continue
        letters += 1
        code = ord(char)
        if (
            0x3400 <= code <= 0x4DBF
            or 0x4E00 <= code <= 0x9FFF
            or 0xF900 <= code <= 0xFAFF
        ):
            han += 1
        elif 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF:
            kana += 1
        elif 0x0E00 <= code <= 0x0EFF or 0x1780 <= code <= 0x17FF:
            thai += 1
    if not letters:
        return False, 3
    widths = [(han, 3), (kana, 4), (thai, 7)]
    count, width = max(widths)
    if count >= SCRIPT_SHARE * letters:
        return True, width
    return False, 3


def _elements(text: str) -> tuple[list[str], int]:
    """The units a shingle window slides over: characters (spaces removed) or words."""
    is_character, width = _script_width(text)
    if is_character:
        return list(text.replace(" ", "")), width
    return text.split(), width


def tokens(body: str | None) -> list[str]:
    """The fingerprint's shingles as strings, with their multiplicity kept.

    Word shingles join their words with a space; character shingles are substrings of the
    spaceless text. A text shorter than one shingle yields itself as a single shingle, so
    the < ``MIN_TOKENS`` floor still rejects it in `fingerprint`.
    """
    text = normalize(body)
    if not text:
        return []
    is_character, width = _script_width(text)
    elements = list(text.replace(" ", "")) if is_character else text.split()
    joiner = "" if is_character else " "
    if len(elements) < width:
        return [joiner.join(elements)] if elements else []
    return [
        joiner.join(elements[index : index + width])
        for index in range(len(elements) - width + 1)
    ]


def _shingle_hashes(text: str) -> np.ndarray[Any, Any]:
    """One 64-bit hash per shingle of the normalized text.

    Each element (word or character) is hashed with ``xxh64``; a window's hashes are
    combined as ``h1*K^2 + h2*K + h3`` (Horner form, generalized to the window width)
    and run through a splitmix-style finaliser. An XOR of rotations would let two
    different windows that share elements cancel; the polynomial-plus-finaliser does not.
    Element hashes are cached: a chapter repeats its words and its characters a lot.
    """
    elements, width = _elements(text)
    if len(elements) < width:
        return np.zeros(0, dtype=np.uint64)
    cache: dict[str, int] = {}
    element_hashes = np.empty(len(elements), dtype=np.uint64)
    for index, element in enumerate(elements):
        hashed = cache.get(element)
        if hashed is None:
            hashed = xxhash.xxh64_intdigest(element.encode("utf-8"), seed=0)
            cache[element] = hashed
        element_hashes[index] = hashed
    combined = element_hashes[: len(elements) - width + 1].copy()
    for offset in range(1, width):
        combined = combined * _MIX_K + element_hashes[offset : offset + combined.size]
    # Splitmix64 finaliser (the murmur3 fmix64 constants).
    combined ^= combined >> np.uint64(30)
    combined *= _MIX_A
    combined ^= combined >> np.uint64(27)
    combined *= _MIX_B
    combined ^= combined >> np.uint64(31)
    return combined


def _simhash(hashes: np.ndarray[Any, Any]) -> int:
    """The 64-bit simhash of ``hashes``: bit *i* is set when most tokens have bit *i*.

    Counted in blocks so the shingle × 64 bit matrix stays a few megabytes: a 100 k-shingle
    chapter would otherwise allocate 50 MB in one go.
    """
    counts = np.zeros(64, dtype=np.uint64)
    shifts = np.arange(64, dtype=np.uint64)
    for start in range(0, hashes.size, _SIMHASH_BLOCK):
        block = hashes[start : start + _SIMHASH_BLOCK]
        counts += ((block[:, None] >> shifts) & np.uint64(1)).sum(axis=0)
    weights = (counts * 2 > hashes.size).astype(np.uint64)
    return int(np.bitwise_or.reduce(weights << shifts))


def fingerprint(body: str | None) -> tuple[int, int] | None:
    """``(simhash, norm_length)`` for a body, or None under ``MIN_TOKENS`` shingles.

    ``norm_length`` is the shingle count: the same units the hash is taken over.
    """
    hashes = _shingle_hashes(normalize(body))
    if hashes.size < MIN_TOKENS:
        return None
    return _simhash(hashes), int(hashes.size)


def hamming(a: int, b: int) -> int:
    """The number of differing bits of two 64-bit hashes, signed or unsigned.

    Masked to 64 bits: on a negative operand ``a ^ b`` has the sign bits of both two's
    complements, and a signed value reaching here unfolded would otherwise make every pair
    look identical (deletion would then remove a source on a false match).
    """
    return (int(a ^ b) & 0xFFFF_FFFF_FFFF_FFFF).bit_count()


def near_duplicate(
    fp_a: int | None, len_a: int | None, fp_b: int | None, len_b: int | None
) -> bool:
    """Whether two fingerprinted bodies are the same text (the two rules above)."""
    if fp_a is None or fp_b is None or not len_a or not len_b:
        return False
    if hamming(fp_a, fp_b) > NEAR_DUPLICATE_BITS:
        return False
    return abs(len_a - len_b) <= LENGTH_TOLERANCE * max(len_a, len_b)


def to_signed(value: int) -> int:
    """The signed ``BIGINT`` form of an unsigned 64-bit fingerprint."""
    return value - 2**64 if value >= 2**63 else value


def from_signed(value: int) -> int:
    """The unsigned form of a fingerprint read back from the ``BIGINT`` column."""
    return value + 2**64 if value < 0 else value
