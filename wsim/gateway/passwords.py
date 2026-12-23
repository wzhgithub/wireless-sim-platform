"""Password hashing for Remote Job Gateway accounts: deliberately slow, salted, one-way.

Scheme and work factor
----------------------
Passwords are hashed with **scrypt** from the ``cryptography`` package the platform already
depends on — memory-hard, so neither GPUs nor dedicated hardware make guessing cheap. The work
factor chosen for new hashes is ``n=2**14, r=8, p=1`` over a 32-byte key and a 16-byte random
salt, which costs tens of milliseconds per check: imperceptible on sign-in, punishing at scale
for anyone guessing. The parameters are **encoded in every stored hash**
(``scrypt$n$r$p$salt$digest``, hex-encoded), so raising the work factor later changes only what
:data:`hash_password` writes: :func:`verify_password` reads the parameters a hash carries and
old hashes keep verifying — no migration, no invalidated accounts.

The hash is all that is stored
    No password, reversible encoding or encryption of it ever reaches the store — a stored hash
    verifies a password, and nothing reads one back. The check compares the derived keys with
    ``hmac.compare_digest``, so a crafted ``stored`` value cannot shorten the comparison.
"""

from __future__ import annotations

import hmac
import secrets

from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

__all__ = ["hash_password", "verify_password"]

#: Scheme tag every hash this module writes begins with.
_SCHEME = "scrypt"
#: Work factor of new hashes: scrypt cost is n * r * 128 bytes of memory per check.
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
#: Length of the derived key, and of the random salt.
_KEY_LENGTH = 32
_SALT_LENGTH = 16


def hash_password(password: str) -> str:
    """The stored form of ``password``: salted scrypt with its parameters encoded in the hash."""
    salt = secrets.token_bytes(_SALT_LENGTH)
    digest = _derive(password, salt, length=_KEY_LENGTH, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return "$".join(
        (_SCHEME, str(_SCRYPT_N), str(_SCRYPT_R), str(_SCRYPT_P), salt.hex(), digest.hex())
    )


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` matches the ``stored`` hash, at the parameters the hash carries.

    A value this module did not write — another scheme, malformed fields, impossible parameters —
    verifies ``False`` instead of raising: a hash is data, and data can be wrong.
    """
    fields = stored.split("$")
    if len(fields) != 6 or fields[0] != _SCHEME:
        return False
    scheme_tag, n_text, r_text, p_text, salt_text, digest_text = fields
    try:
        parameters = (int(n_text), int(r_text), int(p_text))
        salt, digest = bytes.fromhex(salt_text), bytes.fromhex(digest_text)
        if not salt or not digest:
            raise ValueError("empty salt or digest")
    except ValueError:
        return False
    n, r, p = parameters
    try:
        derived = _derive(password, salt, length=len(digest), n=n, r=r, p=p)
    except ValueError:  # parameters that scrypt itself refuses
        return False
    return hmac.compare_digest(derived, digest)


def _derive(password: str, salt: bytes, *, length: int, n: int, r: int, p: int) -> bytes:
    """Run scrypt once over ``password`` with the given parameters."""
    return Scrypt(salt=salt, length=length, n=n, r=r, p=p).derive(password.encode("utf-8"))
