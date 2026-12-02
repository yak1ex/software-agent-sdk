"""Tests for the Cipher utility class."""

import hashlib
from base64 import b64encode, urlsafe_b64encode

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from openhands.sdk.utils.cipher import Cipher


def test_cipher_encrypt_decrypt():
    """Test basic encryption and decryption functionality."""
    # Generate a proper Fernet key
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    secret = SecretStr("my-secret-api-key")

    # Test encryption
    encrypted = cipher.encrypt(secret)
    assert encrypted is not None
    assert encrypted != secret.get_secret_value()
    assert isinstance(encrypted, str)

    # Test decryption
    decrypted = cipher.decrypt(encrypted)
    assert decrypted is not None
    assert decrypted.get_secret_value() == secret.get_secret_value()


def test_cipher_accepts_secret_keys_with_standard_base64_derived_chars():
    key = "a" * 64
    derived = b64encode(hashlib.sha256(key.encode()).digest()).decode("ascii")
    assert "+" in derived or "/" in derived

    cipher = Cipher(key)
    encrypted = cipher.encrypt(SecretStr("profile-api-key"))

    assert encrypted is not None
    decrypted = cipher.decrypt(encrypted)
    assert decrypted is not None
    assert decrypted.get_secret_value() == "profile-api-key"


def test_cipher_decrypts_tokens_created_with_legacy_standard_base64_derivation():
    key = "a" * 64
    digest = hashlib.sha256(key.encode()).digest()
    legacy_text_key = b64encode(digest).decode("ascii")
    assert "+" in legacy_text_key or "/" in legacy_text_key

    # Older cryptography accepted the SDK's standard-base64 Fernet key text.
    # Fernet uses the decoded 32 bytes; URL-safe text for those same bytes must
    # continue decrypting already persisted profile/settings secrets.
    legacy_token = Fernet(urlsafe_b64encode(digest)).encrypt(b"profile-api-key")

    decrypted = Cipher(key).decrypt(legacy_token.decode("ascii"))

    assert decrypted is not None
    assert decrypted.get_secret_value() == "profile-api-key"


def test_cipher_rotation_accepts_previous_key_with_standard_base64_chars():
    old_key = "a" * 64
    token = Cipher(old_key).encrypt(SecretStr("profile-api-key"))
    assert token is not None

    rotated = Cipher("new-key", previous_keys=[old_key])

    assert rotated.try_decrypt_str(token) == "profile-api-key"
    new_token = rotated.rotate(token)
    assert new_token is not None and new_token != token
    assert Cipher("new-key").try_decrypt_str(new_token) == "profile-api-key"


def test_cipher_encrypt_none():
    """Test that encrypting None returns None."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    result = cipher.encrypt(None)
    assert result is None


def test_cipher_decrypt_none():
    """Test that decrypting None returns None."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    result = cipher.decrypt(None)
    assert result is None


def test_cipher_decrypt_invalid_data():
    """Test that decrypting invalid data returns None and logs warning."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    # Test with completely invalid data
    result = cipher.decrypt("invalid-encrypted-data")
    assert result is None

    # Test with malformed base64
    result = cipher.decrypt("not-base64!")
    assert result is None


def test_cipher_decrypt_wrong_key():
    """Test that decrypting with wrong key returns None and logs warning."""
    # Create two different keys
    key1 = urlsafe_b64encode(b"a" * 32).decode("ascii")
    key2 = urlsafe_b64encode(b"b" * 32).decode("ascii")

    cipher1 = Cipher(key1)
    cipher2 = Cipher(key2)

    secret = SecretStr("test-secret")

    # Encrypt with first cipher
    encrypted = cipher1.encrypt(secret)
    assert encrypted is not None

    # Try to decrypt with second cipher (wrong key)
    result = cipher2.decrypt(encrypted)
    assert result is None


def test_cipher_fernet_caching():
    """Test that Fernet instance is cached properly."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    # Get Fernet instance twice
    fernet1 = cipher._get_fernet()
    fernet2 = cipher._get_fernet()

    # Should be the same instance (cached)
    assert fernet1 is fernet2
    assert isinstance(fernet1, Fernet)


def test_cipher_with_real_fernet_key():
    """Test cipher with a real Fernet-generated key."""
    # Generate a proper Fernet key
    fernet_key = Fernet.generate_key()
    key = fernet_key.decode("ascii")

    cipher = Cipher(key)
    secret = SecretStr("test-api-key-12345")

    # Test round-trip encryption/decryption
    encrypted = cipher.encrypt(secret)
    decrypted = cipher.decrypt(encrypted)

    assert decrypted is not None
    assert decrypted.get_secret_value() == secret.get_secret_value()


def test_cipher_multiple_encryptions_different():
    """Test that multiple encryptions of the same value produce different results."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    secret = SecretStr("same-secret")

    # Encrypt the same secret multiple times
    encrypted1 = cipher.encrypt(secret)
    encrypted2 = cipher.encrypt(secret)

    # Results should be different (due to Fernet's built-in randomness)
    assert encrypted1 != encrypted2

    # But both should decrypt to the same value
    decrypted1 = cipher.decrypt(encrypted1)
    decrypted2 = cipher.decrypt(encrypted2)

    assert decrypted1 is not None
    assert decrypted2 is not None

    assert decrypted1.get_secret_value() == secret.get_secret_value()
    assert decrypted2.get_secret_value() == secret.get_secret_value()


def test_cipher_empty_string():
    """Test encryption/decryption of empty string."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    secret = SecretStr("")

    encrypted = cipher.encrypt(secret)
    assert encrypted is not None
    assert encrypted != ""

    decrypted = cipher.decrypt(encrypted)
    assert decrypted is not None
    assert decrypted.get_secret_value() == ""


def test_cipher_unicode_content():
    """Test encryption/decryption of unicode content."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    secret = SecretStr("🔐 Secret with émojis and ñoñ-ASCII chars! 中文")

    encrypted = cipher.encrypt(secret)
    decrypted = cipher.decrypt(encrypted)

    assert decrypted is not None
    assert decrypted.get_secret_value() == secret.get_secret_value()


def test_cipher_long_content():
    """Test encryption/decryption of long content."""
    key = urlsafe_b64encode(b"a" * 32).decode("ascii")
    cipher = Cipher(key)

    # Create a long secret (1KB)
    long_secret = "x" * 1024
    secret = SecretStr(long_secret)

    encrypted = cipher.encrypt(secret)
    decrypted = cipher.decrypt(encrypted)

    assert decrypted is not None
    assert decrypted.get_secret_value() == long_secret


def test_cipher_decrypts_with_previous_key_and_encrypts_with_current():
    old = Cipher("old-key")
    token = old.encrypt(SecretStr("value"))
    assert token is not None

    rotated = Cipher("new-key", previous_keys=["old-key"])
    decrypted = rotated.decrypt(token)
    assert decrypted is not None
    assert decrypted.get_secret_value() == "value"
    assert rotated.try_decrypt_str(token) == "value"
    assert not rotated.is_current(token)

    fresh = rotated.encrypt(SecretStr("value"))
    assert fresh is not None
    assert rotated.is_current(fresh)
    # A new token is under the new key only: the old key cannot read it.
    assert old.decrypt(fresh) is None
    assert Cipher("new-key").try_decrypt_str(fresh) == "value"


def test_cipher_rotate():
    token = Cipher("old-key").encrypt(SecretStr("value"))
    assert token is not None
    rotated = Cipher("new-key", previous_keys=["older-key", "old-key"])

    new_token = rotated.rotate(token)
    assert new_token is not None and new_token != token
    assert rotated.is_current(new_token)
    # After rotation the previous key is no longer needed.
    assert Cipher("new-key").try_decrypt_str(new_token) == "value"
    # A token already under the current key is returned unchanged.
    assert rotated.rotate(new_token) == new_token
    # No configured key can decrypt it: nothing to rotate to.
    assert Cipher("new-key", previous_keys=["other"]).rotate(token) is None


def test_cipher_without_the_old_key_cannot_decrypt():
    token = Cipher("old-key").encrypt(SecretStr("value"))
    assert token is not None
    cipher = Cipher("new-key", previous_keys=["unrelated"])
    assert cipher.decrypt(token) is None
    assert cipher.try_decrypt_str(token) is None


def test_cipher_previous_keys_drop_blanks_and_the_current_key():
    cipher = Cipher("k", previous_keys=["", "  ", "k", "a", "a", "b"])
    assert cipher.previous_keys == ("a", "b")


def test_cipher_derives_urlsafe_fernet_key(monkeypatch: pytest.MonkeyPatch):
    """Derived Fernet keys must use URL-safe base64 for cryptography>=51."""
    key = urlsafe_b64encode(b"b" * 32).decode("ascii")
    std_b64 = b64encode(hashlib.sha256(key.encode()).digest())
    assert b"+" in std_b64 and b"/" in std_b64

    captured_keys: list[bytes] = []
    real_fernet = Fernet

    def tracking_fernet(derived_key: bytes) -> Fernet:
        captured_keys.append(derived_key)
        return real_fernet(derived_key)

    monkeypatch.setattr("openhands.sdk.utils.cipher.Fernet", tracking_fernet)

    prev_keys = ["old-key", "new-key"]
    cipher = Cipher(key, previous_keys=prev_keys)
    token = cipher.encrypt(SecretStr("urlsafe-secret"))
    assert token is not None

    decrypted = cipher.decrypt(token)
    assert decrypted is not None
    assert decrypted.get_secret_value() == "urlsafe-secret"
    assert cipher.try_decrypt_str(token) == "urlsafe-secret"

    expected_keys = [
        urlsafe_b64encode(hashlib.sha256(k.encode()).digest())
        for k in [key, *prev_keys]
    ]
    assert captured_keys == expected_keys
    for derived in captured_keys:
        assert b"+" not in derived
        assert b"/" not in derived

    # Cross-check compatibility with a directly constructed Fernet instance
    # (which yields the same 32-byte key decoded by cryptography<=50.x).
    direct_fernet = real_fernet(
        urlsafe_b64encode(hashlib.sha256(key.encode()).digest())
    )
    legacy_style_token = direct_fernet.encrypt(b"legacy-payload").decode("ascii")
    legacy_decrypted = cipher.decrypt(legacy_style_token)
    assert legacy_decrypted is not None
    assert legacy_decrypted.get_secret_value() == "legacy-payload"
    assert cipher.is_current(legacy_style_token)
    assert cipher.rotate(legacy_style_token) == legacy_style_token

    # Key rotation from an old key whose standard base64 also has '+'/'/'
    old_cipher = Cipher("old-key")
    old_token = old_cipher.encrypt(SecretStr("rotated-payload"))
    assert old_token is not None
    assert cipher.try_decrypt_str(old_token) == "rotated-payload"
    assert not cipher.is_current(old_token)
    rotated_token = cipher.rotate(old_token)
    assert rotated_token is not None and rotated_token != old_token
    assert cipher.is_current(rotated_token)
    assert Cipher(key).try_decrypt_str(rotated_token) == "rotated-payload"
