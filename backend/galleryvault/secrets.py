from __future__ import annotations

import base64
import hashlib
import json
import os
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
_SALT = b"galleryvault-at-rest-v1"
_ITERATIONS = 200_000
_NONCE_BYTES = 12


@lru_cache(maxsize=1)
def _key() -> bytes | None:
    raw = os.environ.get("ENCRYPTION_KEY", "").strip()
    if not raw:
        return None
    return hashlib.pbkdf2_hmac("sha256", raw.encode(), _SALT, _ITERATIONS, dklen=32)


def encryption_enabled() -> bool:
    return _key() is not None


def is_encrypted(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(plaintext: str) -> str:
    key = _key()
    if key is None or not plaintext:
        return plaintext
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode(), None)
    return PREFIX + base64.urlsafe_b64encode(nonce + ciphertext).decode().rstrip("=")


def decrypt(token: str) -> str:
    key = _key()
    if key is None or not token.startswith(PREFIX):
        return token
    try:
        raw = base64.urlsafe_b64decode(
            token[len(PREFIX):] + "=" * (-len(token[len(PREFIX):]) % 4)
        )
        nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
        return AESGCM(key).decrypt(nonce, ciphertext, None).decode()
    except Exception:  # noqa: BLE001
        return token


def decrypt_or_plain(value: object) -> object:
    return decrypt(value) if is_encrypted(value) else value


def encrypt_json(data: object) -> str:
    return encrypt(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def decrypt_json_or_value(value: object) -> object:
    if is_encrypted(value):
        try:
            return json.loads(decrypt(value))
        except (ValueError, TypeError):
            return value
    return value
