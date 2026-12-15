"""AES-GCM encryption helper tests (P.F.2)."""
from __future__ import annotations

import pytest

from app.modules import secrets_encryption as enc


# ─────────────────────── master key resolution ───────────────────────


def test_missing_master_key_raises(monkeypatch):
    monkeypatch.delenv("TRA_MASTER_KEY", raising=False)
    monkeypatch.delenv("TRA_MASTER_KEY_v1", raising=False)
    with pytest.raises(enc.MasterKeyMissing):
        enc.encrypt("hello")


def test_wrong_size_master_key_raises(monkeypatch):
    monkeypatch.setenv("TRA_MASTER_KEY", "deadbeef")  # 4 bytes
    with pytest.raises(enc.MasterKeyMissing, match="32 bytes"):
        enc.encrypt("hello")


def test_generate_master_key_returns_64_hex_chars():
    key = enc.generate_master_key()
    # 32 bytes hex-encoded = 64 chars.
    assert len(key) == 64
    assert all(c in "0123456789abcdef" for c in key)


# ─────────────────────── round-trip ───────────────────────


@pytest.fixture
def key(monkeypatch):
    """Provide a deterministic test master key."""
    k = "ff" * 32
    monkeypatch.setenv("TRA_MASTER_KEY", k)
    return k


def test_encrypt_decrypt_round_trip(key):
    plaintext = "alpaca-secret-key-AKXXXXXXXXX"
    envelope = enc.encrypt(plaintext)
    assert envelope != plaintext
    assert ":" in envelope
    decrypted = enc.decrypt(envelope)
    assert decrypted == plaintext


def test_encrypt_empty_string_returns_empty(key):
    assert enc.encrypt("") == ""


def test_decrypt_empty_returns_empty(key):
    assert enc.decrypt("") == ""


def test_optional_helpers_pass_through_none(key):
    assert enc.encrypt_optional(None) is None
    assert enc.decrypt_optional(None) is None
    assert enc.encrypt_optional("") == ""
    assert enc.decrypt_optional("") == ""


def test_encrypt_produces_different_ciphertext_each_call(key):
    """Nonce must be random — same plaintext → different envelope each time."""
    a = enc.encrypt("same")
    b = enc.encrypt("same")
    assert a != b
    # But both decrypt to the same plaintext.
    assert enc.decrypt(a) == enc.decrypt(b) == "same"


# ─────────────────────── tampering / wrong key ───────────────────────


def test_tampered_ciphertext_raises(key):
    envelope = enc.encrypt("important")
    # Flip a base64 char in the ciphertext portion. We use a
    # bit-pattern-distinct replacement (X vs the original char) so
    # the flip is guaranteed to mutate the decoded bytes regardless
    # of where the cipher starts. Repeat until we land on a char
    # that's guaranteed different.
    parts = envelope.split(":")
    last = parts[-1] or "AAAA"
    # Pick a replacement char that differs from the existing first char.
    repl = "Z" if last[0] != "Z" else "Y"
    parts[-1] = repl + last[1:]
    tampered = ":".join(parts)
    with pytest.raises(enc.DecryptError):
        enc.decrypt(tampered)


def test_malformed_envelope_raises(key):
    with pytest.raises(enc.DecryptError, match="malformed envelope"):
        enc.decrypt("not-an-envelope")


def test_wrong_key_id_raises(monkeypatch):
    """A v1 ciphertext can't be decrypted by a different v2 key."""
    # Encrypt under v1
    monkeypatch.setenv("TRA_MASTER_KEY", "11" * 32)
    envelope_v1 = enc.encrypt("secret")

    # Now switch the v1 master key to something else.
    monkeypatch.setenv("TRA_MASTER_KEY", "22" * 32)
    with pytest.raises(enc.DecryptError):
        enc.decrypt(envelope_v1)


# ─────────────────────── key rotation ───────────────────────


def test_rotation_via_versioned_key_envs(monkeypatch):
    """Encrypt under v1; rotate — TRA_MASTER_KEY_v1 retains the old key
    so old envelopes still decrypt while new ones use v2."""
    monkeypatch.setenv("TRA_MASTER_KEY", "aa" * 32)
    old_envelope = enc.encrypt("legacy")

    # Rotate: keep old as TRA_MASTER_KEY_v1; install fresh under TRA_MASTER_KEY
    monkeypatch.setenv("TRA_MASTER_KEY_v1", "aa" * 32)
    monkeypatch.setenv("TRA_MASTER_KEY", "bb" * 32)
    new_envelope = enc.encrypt("modern", key_id="v2")

    # Old envelope still decrypts via the v1 slot.
    assert enc.decrypt(old_envelope) == "legacy"
    # New envelope decrypts via the active key.
    assert enc.decrypt(new_envelope) == "modern"
