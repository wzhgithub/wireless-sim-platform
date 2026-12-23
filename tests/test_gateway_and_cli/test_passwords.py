"""Seam S5 — gateway account passwords: deliberately slow, salted, and never reversible.

The stored hash is the only thing that ever outlives a sign-in attempt: it must verify its own
password, refuse every other, differ between two users who chose the same password, and carry the
parameters it was made with, so that raising the work factor later does not invalidate it.
"""

from __future__ import annotations

from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from wsim.gateway.passwords import hash_password, verify_password

PASSWORD = "correct horse battery staple"
OTHER = "another password entirely"


def test_a_hash_verifies_its_own_password_and_rejects_another() -> None:
    stored = hash_password(PASSWORD)

    assert verify_password(PASSWORD, stored) is True
    assert verify_password(OTHER, stored) is False


def test_two_users_with_the_same_password_get_different_hashes() -> None:
    first = hash_password(PASSWORD)
    second = hash_password(PASSWORD)

    assert first != second  # each hash carries its own random salt
    assert verify_password(PASSWORD, first) and verify_password(PASSWORD, second)


def test_the_stored_hash_does_not_contain_the_password() -> None:
    stored = hash_password(PASSWORD)

    assert PASSWORD not in stored
    assert PASSWORD.encode("utf-8") not in stored.encode("utf-8")


def test_a_hash_made_with_other_parameters_still_verifies() -> None:
    """The parameters live in the hash, so a changed work factor verifies old hashes as they are."""
    salt = bytes(range(16))
    kdf = Scrypt(salt=salt, length=32, n=256, r=4, p=2)  # a work factor the module no longer picks
    digest = kdf.derive(PASSWORD.encode("utf-8"))
    stored = f"scrypt$256$4$2${salt.hex()}${digest.hex()}"

    assert verify_password(PASSWORD, stored) is True
    assert verify_password(OTHER, stored) is False


def test_a_stored_hash_that_is_not_a_hash_verifies_false_instead_of_raising() -> None:
    assert verify_password(PASSWORD, "not a hash at all") is False
    assert verify_password(PASSWORD, "scrypt:16384:8:1:not-hex:not-hex") is False
