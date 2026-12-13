"""AES-GCM and HKDF for sources whose chapter payloads are sealed with WebCrypto.

The runtime image ships no crypto library (no ``cryptography``, no ``pycryptodome``)
and shells out to nothing, so the AEAD a source needs is implemented here once:
AES-256-GCM decryption and HKDF-SHA256. Sources that carry their own scheme keep
using it; this module exists because two of them (``sources/en/z/zenithtls.py``,
``sources/en/n/nulltranslation.py``) read the same WebCrypto layout, where the page
JS does ``deriveKey``/``decrypt`` in the browser:

* the 16-byte GCM tag is the tail of the ciphertext, and there is no additional data;
* the key is derived with HKDF-SHA256 when the payload carries a salt, or is served
  as raw bytes by the site's API.

Speed: this is a table-driven AES, fast enough for one chapter body per request
(~5-30 KB) and never called in a tight loop. It is not constant-time: it takes no
attacker-chosen input and only decrypts data a source already fetched, so the
timing side channel a real AEAD library guards against does not apply here.

Run ``python -m lncrawl.utils.aesgcm`` to check the vectors below (they were
produced with Node's ``crypto`` against the same key/IV/plaintext).
"""

import base64
import hashlib
import hmac
import struct

__all__ = ["b64url_decode", "gcm_decrypt", "hkdf_sha256"]

_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)
_BLOCK = 16
_TAG = 16
# x^128 + x^7 + x^2 + x + 1 in GCM's reflected bit order: the reduction constant.
_GF_R = 0xE1 << 120


def _build_sbox() -> list[int]:
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = (
            q
            ^ ((q << 1) | (q >> 7))
            ^ ((q << 2) | (q >> 6))
            ^ ((q << 3) | (q >> 5))
            ^ ((q << 4) | (q >> 4))
        ) & 0xFF
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


_SBOX = _build_sbox()


def _build_mul(times: int) -> list[int]:
    """Multiplication table by ``times`` (2 or 3) in GF(2^8)."""
    table = []
    for value in range(256):
        product = 0
        a, b = value, times
        while b:
            if b & 1:
                product ^= a
            a <<= 1
            if a & 0x100:
                a ^= 0x11B
            b >>= 1
        table.append(product & 0xFF)
    return table


_MUL2 = _build_mul(2)
_MUL3 = _build_mul(3)


def _expand_key(key: bytes) -> list[list[int]]:
    """AES round keys: ``len(key) // 4 + 7`` entries of 16 bytes, flattened."""
    nk = len(key) // 4
    rounds = nk + 6
    words = [list(key[i * 4 : i * 4 + 4]) for i in range(nk)]
    for index in range(nk, 4 * (rounds + 1)):
        temp = list(words[index - 1])
        if index % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[byte] for byte in temp]
            temp[0] ^= _RCON[index // nk - 1]
        elif nk > 6 and index % nk == 4:
            temp = [_SBOX[byte] for byte in temp]
        words.append([words[index - nk][j] ^ temp[j] for j in range(4)])
    return [
        [byte for word in words[4 * r : 4 * r + 4] for byte in word]
        for r in range(rounds + 1)
    ]


def _encrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    """One AES block encryption; GCM needs the forward cipher only."""
    state = [value ^ key for value, key in zip(block, round_keys[0])]
    for round_key in round_keys[1:-1]:
        # SubBytes + ShiftRows fused into the column order the MixColumns step wants.
        mixed = [
            _SBOX[state[0]],
            _SBOX[state[5]],
            _SBOX[state[10]],
            _SBOX[state[15]],
            _SBOX[state[4]],
            _SBOX[state[9]],
            _SBOX[state[14]],
            _SBOX[state[3]],
            _SBOX[state[8]],
            _SBOX[state[13]],
            _SBOX[state[2]],
            _SBOX[state[7]],
            _SBOX[state[12]],
            _SBOX[state[1]],
            _SBOX[state[6]],
            _SBOX[state[11]],
        ]
        state = [
            value
            for column in range(4)
            for value in (
                round_key[column * 4]
                ^ _MUL2[mixed[column * 4]]
                ^ _MUL3[mixed[column * 4 + 1]]
                ^ mixed[column * 4 + 2]
                ^ mixed[column * 4 + 3],
                round_key[column * 4 + 1]
                ^ mixed[column * 4]
                ^ _MUL2[mixed[column * 4 + 1]]
                ^ _MUL3[mixed[column * 4 + 2]]
                ^ mixed[column * 4 + 3],
                round_key[column * 4 + 2]
                ^ mixed[column * 4]
                ^ mixed[column * 4 + 1]
                ^ _MUL2[mixed[column * 4 + 2]]
                ^ _MUL3[mixed[column * 4 + 3]],
                round_key[column * 4 + 3]
                ^ _MUL3[mixed[column * 4]]
                ^ mixed[column * 4 + 1]
                ^ mixed[column * 4 + 2]
                ^ _MUL2[mixed[column * 4 + 3]],
            )
        ]
    final = [
        _SBOX[state[0]],
        _SBOX[state[5]],
        _SBOX[state[10]],
        _SBOX[state[15]],
        _SBOX[state[4]],
        _SBOX[state[9]],
        _SBOX[state[14]],
        _SBOX[state[3]],
        _SBOX[state[8]],
        _SBOX[state[13]],
        _SBOX[state[2]],
        _SBOX[state[7]],
        _SBOX[state[12]],
        _SBOX[state[1]],
        _SBOX[state[6]],
        _SBOX[state[11]],
    ]
    return bytes(value ^ key for value, key in zip(final, round_keys[-1]))


def _gf_mul(x: int, y: int) -> int:
    """Multiply two GF(2^128) elements in GCM's bit-reflected representation."""
    product = 0
    value = y
    for bit in range(127, -1, -1):
        if (x >> bit) & 1:
            product ^= value
        value = (value >> 1) ^ _GF_R if value & 1 else value >> 1
    return product


def _ghash(auth_key: int, data: bytes) -> int:
    state = 0
    for offset in range(0, len(data), _BLOCK):
        block = data[offset : offset + _BLOCK]
        state = _gf_mul(state ^ int.from_bytes(block, "big"), auth_key)
    return state


def _pad(data: bytes) -> bytes:
    return data + b"\x00" * (-len(data) % _BLOCK)


def _tag_of(
    auth_key: int, j0: bytes, ciphertext: bytes, round_keys: list[list[int]]
) -> bytes:
    lengths = struct.pack(">QQ", 0, len(ciphertext) * 8)
    auth = _ghash(auth_key, _pad(ciphertext) + lengths)
    mask = _encrypt_block(j0, round_keys)
    return (int.from_bytes(mask, "big") ^ auth).to_bytes(_TAG, "big")


def gcm_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """Decrypt ``ciphertext || 16-byte tag`` with AES-GCM; no additional data.

    Raises ``ValueError`` when the tag does not match (a wrong key, a truncated
    payload or a site that changed its scheme).
    """
    if len(key) != 32:
        raise ValueError(f"AES-256-GCM needs a 32-byte key, got {len(key)}")
    if len(data) < _TAG:
        raise ValueError("GCM payload shorter than its tag")

    round_keys = _expand_key(key)

    def encrypt(block: bytes) -> bytes:
        return _encrypt_block(block, round_keys)

    auth_key = int.from_bytes(encrypt(b"\x00" * _BLOCK), "big")
    if len(iv) == 12:
        j0 = iv + b"\x00\x00\x00\x01"
    else:
        # Only reachable for an IV a site never sends: the generic derivation.
        # Per SP 800-38D, J0 *is* the GHASH value (no extra encryption).
        j0 = _ghash(auth_key, _pad(iv) + struct.pack(">QQ", 0, len(iv) * 8)).to_bytes(
            _BLOCK, "big"
        )

    ciphertext, tag = data[:-_TAG], data[-_TAG:]
    plaintext = bytearray()
    counter = int.from_bytes(j0[-4:], "big")
    for offset in range(0, len(ciphertext), _BLOCK):
        counter = (counter + 1) & 0xFFFFFFFF
        keystream = encrypt(j0[:12] + struct.pack(">I", counter))
        plaintext += bytes(
            a ^ b for a, b in zip(ciphertext[offset : offset + _BLOCK], keystream)
        )

    expected = _tag_of(auth_key, j0, ciphertext, round_keys)
    if not hmac.compare_digest(expected, tag):
        raise ValueError("GCM tag mismatch: wrong key or tampered payload")
    return bytes(plaintext)


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int = 32) -> bytes:
    """HKDF-SHA256 (extract-then-expand), as WebCrypto's ``deriveKey`` does it."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def b64url_decode(value: str) -> bytes:
    """Decode base64url without padding, as a page's ``atob``-based helper does."""
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _self_check() -> None:
    """Vectors generated with Node's crypto (same key, IV and plaintext)."""
    key = bytes(index * 7 + 3 for index in range(32))
    iv = bytes(index * 5 + 1 for index in range(12))
    expected = (
        "4245e1e1cca7e5e3a19146fc22fb30e9",
        "452c1102cad75c76e0810b00b542f5b7f3",
        "453c7102cd8e8cfb47a2e3fb04848c400623ba6b363994b15c6ca599fe848e",
        "453c7102cd8e8cfb47a2e3fb04848c6b09cdc1332a5d7f3767c7b18e1d4093e1",
        "453c7102cd8e8cfb47a2e3fb04848c6b5b34fe24f9331cecd48b1ae020013dd291",
        "453c7102cd8e8cfb47a2e3fb04848c6b5b539299b85126d9b0b3014e673c773b3e6c652bead7f4207fc63734f413247d6710d293eb3114ca8a23f64720c58b3a",
    )
    for size, ciphertext in zip((0, 1, 15, 16, 17, 48), expected):
        plaintext = bytes((index * 31 + 11) & 0xFF for index in range(size))
        if gcm_decrypt(key, iv, bytes.fromhex(ciphertext)) != plaintext:
            raise AssertionError(f"GCM vector of {size} bytes failed")
    derived = hkdf_sha256(
        b"zenith:chapter-text:7f3c9a1e5b2d48c6a0e4f9b1d3c7e2a8",
        b"0123456789abcdef",
        b"zenith-chapter-v1",
        32,
    )
    if (
        derived.hex()
        != "3ba7f093417e85eb62458dcfcc52e9f6a5abad7e1b1734da3d4e8da0fbcad1e4"
    ):
        raise AssertionError("HKDF vector failed")
    print("aesgcm self-check OK")  # noqa: T201 -- self-check output


if __name__ == "__main__":
    _self_check()
