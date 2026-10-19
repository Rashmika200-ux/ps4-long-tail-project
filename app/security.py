"""Security helpers: SHA-256 fingerprints, HMAC-SHA-256, and optional AES-256-GCM.

These helpers are not a certification claim. Production key management and key rotation
must be designed before storing real credentials.
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .settings import APP_ENCRYPTION_KEY, WEBHOOK_SHARED_SECRET


def sha256_fingerprint(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def sign_webhook(payload: bytes, secret: str | None = None) -> str:
    key = (secret if secret is not None else WEBHOOK_SHARED_SECRET).encode("utf-8")
    if not key:
        raise ValueError("WEBHOOK_SHARED_SECRET is not configured")
    return "sha256=" + hmac.new(key, payload, hashlib.sha256).hexdigest()


def verify_webhook(payload: bytes, supplied_signature: str, secret: str | None = None) -> bool:
    expected = sign_webhook(payload, secret=secret)
    return hmac.compare_digest(expected, supplied_signature.strip())


def _encryption_key() -> bytes:
    encoded = APP_ENCRYPTION_KEY.strip()
    if not encoded:
        raise ValueError("APP_ENCRYPTION_KEY is not configured")
    try:
        key = base64.urlsafe_b64decode(encoded.encode("ascii"))
    except Exception as exc:
        raise ValueError("APP_ENCRYPTION_KEY must be URL-safe base64 for a 32-byte key") from exc
    if len(key) != 32:
        raise ValueError("APP_ENCRYPTION_KEY must decode to exactly 32 bytes for AES-256-GCM")
    return key


def encrypt_secret(plaintext: str) -> str:
    """Return URL-safe base64 of nonce || AES-GCM ciphertext+tag."""
    key = _encryption_key()
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_secret(token: str) -> str:
    raw = base64.urlsafe_b64decode(token.encode("ascii"))
    if len(raw) < 13:
        raise ValueError("Encrypted secret payload is malformed")
    plaintext = AESGCM(_encryption_key()).decrypt(raw[:12], raw[12:], None)
    return plaintext.decode("utf-8")
