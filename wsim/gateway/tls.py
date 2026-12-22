"""TLS material for the gateway's HTTPS-only transport.

The Remote Job Gateway never speaks plain HTTP. When an administrator has not configured a
certificate, the platform generates a self-signed one here — an EC P-256 key signed with SHA-256,
valid for the names the deployment is reached at plus ``localhost`` and ``127.0.0.1`` — and
``wsim gateway serve`` prints the certificate's path so a client can trust it. Generation is safe
when two gateway processes start at the same time on the same directory: the work is serialized on
a per-directory lock and every file lands by an atomic rename, so a reader never sees a partial
file and the pair on disk always belongs together.

The certificate's validity window is wall-clock business — this module is infrastructure, outside
the deterministic simulation and its injected time.
"""

from __future__ import annotations

import fcntl
import ipaddress
import os
import secrets
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from wsim.contracts import WsimError

__all__ = [
    "CERT_NAME",
    "KEY_NAME",
    "CertificateError",
    "ensure_certificate",
    "generate_self_signed_cert",
    "serving_material",
]

#: File name of the generated certificate inside its directory.
CERT_NAME = "cert.pem"
#: File name of the generated private key inside its directory.
KEY_NAME = "key.pem"
#: Validity of a generated certificate; a self-signed deployment renews by regenerating.
DEFAULT_VALIDITY_DAYS = 3650

#: The names a generated certificate always covers, so the gateway is reachable at them as-is.
LOCAL_NAMES = ("localhost", "127.0.0.1")


class CertificateError(WsimError):
    """TLS material the gateway cannot serve with: a half-configured pair, a missing file, a
    directory that cannot be written."""

    error_code = "CERTIFICATE_ERROR"
    http_status = 500


def generate_self_signed_cert(
    names: str | Sequence[str], validity_days: int
) -> tuple[bytes, bytes]:
    """A self-signed server certificate for ``names`` and its matching private key, both PEM.

    ``names`` is one common name or a sequence of them; the certificate carries a subject
    alternative name for every name given and, always, for ``localhost`` and ``127.0.0.1``. The
    key is an EC P-256 key, the certificate is signed with SHA-256, and the validity starts now
    and lasts ``validity_days`` days.
    """
    given = [names] if isinstance(names, str) else list(names)
    key = ec.generate_private_key(ec.SECP256R1())
    common_name = given[0] if given else "localhost"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(secrets.randbits(63) or 1)
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=validity_days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(_alternative_names(given)), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False
        )
    )
    certificate = builder.sign(key, hashes.SHA256())
    return (
        certificate.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def _alternative_names(names: Sequence[str]) -> list[x509.GeneralName]:
    """Every name as a ``GeneralName``, IP addresses as ``IPAddress`` and the rest as DNS names,
    ``localhost`` and ``127.0.0.1`` always among them."""
    unique = dict.fromkeys((*names, *LOCAL_NAMES))
    chosen: list[x509.GeneralName] = []
    for name in unique:
        try:
            chosen.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            chosen.append(x509.DNSName(name))
    return chosen


def ensure_certificate(directory: Path, *, names: Sequence[str] = ()) -> tuple[Path, Path]:
    """The certificate and key pair of ``directory``, generated when the pair is not there yet.

    Returns the pair already at ``directory`` (``cert.pem`` and ``key.pem``) when both files
    exist; otherwise generates one — also covering ``names`` beyond the defaults — and writes it,
    the key readable by its owner only. Two gateway processes starting together on one directory
    serialize on a lock file, so both end up with the same working pair.
    """
    cert_path, key_path = directory / CERT_NAME, directory / KEY_NAME
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with _directory_lock(directory):
            if not (cert_path.is_file() and key_path.is_file()):
                # The other process may have finished while this one waited for the lock.
                cert_pem, key_pem = generate_self_signed_cert(names, DEFAULT_VALIDITY_DAYS)
                _atomic_write(cert_path, cert_pem, mode=0o644)
                _atomic_write(key_path, key_pem, mode=0o600)
    except OSError as error:
        raise CertificateError(
            f"cannot write the generated TLS certificate into {directory}: {error}",
            details={"directory": str(directory), "reason": "tls_directory_unwritable"},
        ) from error
    return cert_path, key_path


def serving_material(
    tls_certfile: Path | None,
    tls_keyfile: Path | None,
    *,
    generated_dir: Path,
    names: Sequence[str] = (),
) -> tuple[Path, Path]:
    """The certificate and key the gateway serves with: the configured pair, or a generated one.

    A configured pair needs both files — either alone is a :class:`CertificateError`, as is a
    configured file that does not exist. With no certificate configured, one is generated in
    ``generated_dir`` (see :func:`ensure_certificate`), also covering ``names``.
    """
    if (tls_certfile is None) != (tls_keyfile is None):
        raise CertificateError(
            "serve with both --tls-certfile and --tls-keyfile, or with neither (the gateway then"
            " generates a self-signed certificate)",
            details={"reason": "tls_pair_required"},
        )
    if tls_certfile is not None and tls_keyfile is not None:
        for path, what in ((tls_certfile, "certificate"), (tls_keyfile, "key")):
            if not path.is_file():
                raise CertificateError(
                    f"the configured TLS {what} file does not exist: {path}",
                    details={"path": str(path), "reason": "tls_file_not_found"},
                )
        return tls_certfile, tls_keyfile
    return ensure_certificate(generated_dir, names=names)


@contextmanager
def _directory_lock(directory: Path) -> Iterator[None]:
    """Hold the directory's lock file exclusively, so concurrent creators take turns."""
    with open(directory / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _atomic_write(path: Path, payload: bytes, *, mode: int) -> None:
    """Write ``payload`` to ``path`` by a rename, so a concurrent reader never sees a partial
    file, with ``mode`` as the file's permissions."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
