"""Argon2id password hashing. Plaintext passwords never leave this module."""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_HASHER = PasswordHasher()
_MAX_HASH_LENGTH = 255
_DUMMY_HASH = _HASHER.hash("rentmate-login-timing-placeholder")


def hash_password(password: str) -> str:
    encoded = _HASHER.hash(password)
    if not encoded.startswith("$argon2id$") or len(encoded) > _MAX_HASH_LENGTH:
        raise RuntimeError("password hash is not a usable Argon2id encoding")
    return encoded


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_password_hash() -> str:
    """A real Argon2id hash used when the account does not exist."""

    return _DUMMY_HASH
