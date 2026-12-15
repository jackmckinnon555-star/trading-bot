"""AES-GCM encryption for per-tenant credentials at rest (P.F.2).

Per pivot plan §P.13.7. Encrypts per-tenant Alpaca / Anthropic /
Finnhub keys before persisting to the `tenants` table. Master key
comes from env (`TRA_MASTER_KEY` — 32 raw bytes hex-encoded) so the
DB alone is insufficient to decrypt.

Wire format:
    "<key_id>:<base64(nonce)>:<base64(ciphertext+tag)>"

`key_id` lets us rotate the master key without rewriting historical
ciphertexts: keep the old key under `TRA_MASTER_KEY_<id>` while new
ones encrypt under the current `TRA_MASTER_KEY`. Decryption tries the
key matching the embedded `key_id` first.

This module is INTENTIONALLY thin — `cryptography.hazmat.primitives.aead.AESGCM`
is the canonical primitive; we just provide a versioned envelope and a
master-key resolution policy.

Failure modes:
  - Missing master key → `MasterKeyMissing` raised on first encrypt/decrypt.
  - Tampered ciphertext → AESGCM raises InvalidTag; we wrap in `DecryptError`.
  - Wrong key_id → `DecryptError` with details (no info leak).
"""
from __future__ import annotations

import base64
import os
import secrets as _secrets
from dataclasses import dataclass
from typing import Final

import structlog

log = structlog.get_logger("secrets.encryption")


_MASTER_KEY_ENV: Final = "TRA_MASTER_KEY"
_MASTER_KEY_ENV_PREFIX: Final = "TRA_MASTER_KEY_"
_DEFAULT_KEY_ID: Final = "v1"
NONCE_SIZE_BYTES: Final = 12   # AES-GCM standard
KEY_SIZE_BYTES: Final = 32     # AES-256


# ─────────────────────────── exceptions ───────────────────────────


class MasterKeyMissing(RuntimeError):
    """Raised when no `TRA_MASTER_KEY` is configured. Operator must set
    one before the multi-tenant SaaS layer accepts credential writes."""


class DecryptError(RuntimeError):
    """Wraps any cryptography-side failure during decrypt."""


# ─────────────────────────── master-key resolver ───────────────────────────


def _resolve_master_key(key_id: str = _DEFAULT_KEY_ID) -> bytes:
    """Return the 32-byte master key for `key_id`, or raise MasterKeyMissing.

    Resolution order (first hit wins):
      1. `TRA_MASTER_KEY_<id>`   (rotation slot)
      2. `TRA_MASTER_KEY`        (default slot, used as v1)

    The hex-decoded value MUST be exactly 32 bytes (AES-256). Anything
    else raises `MasterKeyMissing` with an explanatory message.
    """
    # Always check the versioned slot first (operator can pin a v1 key
    # via TRA_MASTER_KEY_v1 to retain rotation history). Then fall back
    # to the default slot.
    candidates = [
        _MASTER_KEY_ENV_PREFIX + key_id,
        _MASTER_KEY_ENV,
    ]

    for env_name in candidates:
        raw = os.environ.get(env_name)
        if raw:
            try:
                key = bytes.fromhex(raw.strip())
            except ValueError:
                # Allow base64 fallback for operators who prefer it.
                try:
                    key = base64.urlsafe_b64decode(raw.strip())
                except Exception as e:
                    raise MasterKeyMissing(
                        f"{env_name} is set but is neither hex nor base64: {e}"
                    )
            if len(key) != KEY_SIZE_BYTES:
                raise MasterKeyMissing(
                    f"{env_name} must decode to {KEY_SIZE_BYTES} bytes "
                    f"(AES-256); got {len(key)} bytes"
                )
            return key
    raise MasterKeyMissing(
        f"No master key set. Configure {_MASTER_KEY_ENV} as 32 bytes "
        f"hex-encoded (or base64) before enabling SaaS mode."
    )


def generate_master_key() -> str:
    """Generate a fresh 32-byte master key as a hex string. Operator
    pastes this into `TRA_MASTER_KEY` env (and stores a copy in their
    password manager / KMS — losing it bricks every encrypted credential)."""
    return _secrets.token_hex(KEY_SIZE_BYTES)


# ─────────────────────────── encrypt / decrypt ───────────────────────────


@dataclass(slots=True, frozen=True)
class Envelope:
    """Parsed wire-format envelope. Used internally; `encrypt`/`decrypt`
    operate on the string form."""
    key_id: str
    nonce: bytes
    ciphertext: bytes

    def to_string(self) -> str:
        return ":".join((
            self.key_id,
            base64.urlsafe_b64encode(self.nonce).decode("ascii"),
            base64.urlsafe_b64encode(self.ciphertext).decode("ascii"),
        ))

    @classmethod
    def from_string(cls, s: str) -> Envelope:
        parts = s.split(":", 2)
        if len(parts) != 3:
            raise DecryptError("malformed envelope (need key_id:nonce:ct)")
        try:
            nonce = base64.urlsafe_b64decode(parts[1].encode("ascii"))
            ct = base64.urlsafe_b64decode(parts[2].encode("ascii"))
        except Exception as e:
            raise DecryptError(f"malformed base64: {e}")
        return cls(key_id=parts[0], nonce=nonce, ciphertext=ct)


def encrypt(plaintext: str, *, key_id: str = _DEFAULT_KEY_ID) -> str:
    """Encrypt + return the wire-format envelope string.

    Empty / None plaintext is preserved as-is so the storage layer can
    distinguish "no credential" from "encrypted empty string".
    """
    if not plaintext:
        return ""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _resolve_master_key(key_id)
    aesgcm = AESGCM(key)
    nonce = os.urandom(NONCE_SIZE_BYTES)
    ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return Envelope(key_id=key_id, nonce=nonce, ciphertext=ct).to_string()


def decrypt(envelope_str: str) -> str:
    """Decrypt the wire-format envelope back to plaintext.

    Empty input → empty output (matches `encrypt` semantics).
    """
    if not envelope_str:
        return ""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    env = Envelope.from_string(envelope_str)
    key = _resolve_master_key(env.key_id)
    aesgcm = AESGCM(key)
    try:
        pt = aesgcm.decrypt(env.nonce, env.ciphertext, None)
    except InvalidTag:
        raise DecryptError("authentication tag mismatch — wrong key or tampered ciphertext")
    except Exception as e:
        raise DecryptError(f"decrypt failed: {e}")
    return pt.decode("utf-8")


# ─────────────────────────── convenience for tenant repo ───────────────────────────


def encrypt_optional(plaintext: str | None) -> str | None:
    """Encrypt iff plaintext is truthy; pass-through None / empty."""
    if not plaintext:
        return plaintext
    return encrypt(plaintext)


def decrypt_optional(envelope_str: str | None) -> str | None:
    """Decrypt iff envelope is non-empty; pass-through None / empty."""
    if not envelope_str:
        return envelope_str
    return decrypt(envelope_str)
