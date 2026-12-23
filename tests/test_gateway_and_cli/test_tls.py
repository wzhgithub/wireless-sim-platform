"""TLS material and the HTTPS-only transport: the generated certificate, the serve refusals, and
the client's trust of a self-signed deployment.

The certificate tests read what :func:`generate_self_signed_cert` and :func:`ensure_certificate`
produced. The transport tests start the real uvicorn server with SSL — through ``LiveGateway`` —
and let a real ``GatewayClient`` decide whether to trust it.
"""

from __future__ import annotations

import ipaddress
import stat
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.types import CertificatePublicKeyTypes
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
)
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from wsim.gateway import (
    GATEWAY_CA_FILE_ENV,
    GatewayClient,
    GatewayUnreachableError,
    ensure_certificate,
    generate_self_signed_cert,
    serving_material,
)
from wsim.gateway.tls import CERT_NAME, KEY_NAME, CertificateError
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import live_gateway, make_access_token, make_service, make_user


def wsim() -> Any:
    from wsim.cli.main import app

    return app


def public_bytes_of(key_or_certificate: Any) -> bytes:
    """The wire form of a key's public half, so two halves are compared without type dances."""
    key = cast(CertificatePublicKeyTypes, key_or_certificate.public_key())
    return key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


# --------------------------------------------------------------------------
# The generated certificate
# --------------------------------------------------------------------------


def test_the_generated_certificate_is_valid_now_for_every_name_and_its_key_matches() -> None:
    cert_pem, key_pem = generate_self_signed_cert(
        ["gateway.example.org", "192.168.1.10"], validity_days=30
    )
    certificate = x509.load_pem_x509_certificate(cert_pem)
    key = load_pem_private_key(key_pem, password=None)

    now = datetime.now(UTC)
    assert certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc
    assert (certificate.not_valid_after_utc - certificate.not_valid_before_utc).days == 30
    assert (
        certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        == "gateway.example.org"
    )
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert set(names.get_values_for_type(x509.DNSName)) == {
        "gateway.example.org",
        "localhost",
    }
    assert names.get_values_for_type(x509.IPAddress) == [
        ipaddress.ip_address("192.168.1.10"),
        ipaddress.ip_address("127.0.0.1"),
    ]
    assert public_bytes_of(certificate) == public_bytes_of(key)


def test_the_generated_certificate_takes_a_single_common_name() -> None:
    cert_pem, _ = generate_self_signed_cert("gateway.local", validity_days=1)
    certificate = x509.load_pem_x509_certificate(cert_pem)

    assert certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == (
        "gateway.local"
    )
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "gateway.local" in names.get_values_for_type(x509.DNSName)
    assert "localhost" in names.get_values_for_type(x509.DNSName)


# --------------------------------------------------------------------------
# ensure_certificate
# --------------------------------------------------------------------------


def test_ensure_certificate_generates_a_pair_once_and_then_returns_it(tmp_path: Path) -> None:
    cert_path, key_path = ensure_certificate(tmp_path, names=("gateway.example.org",))
    assert cert_path == tmp_path / CERT_NAME and key_path == tmp_path / KEY_NAME
    cert_bytes, key_bytes = cert_path.read_bytes(), key_path.read_bytes()

    again_cert, again_key = ensure_certificate(tmp_path, names=("gateway.example.org",))

    assert (again_cert, again_key) == (cert_path, key_path)
    # The second call generated nothing: the pair on disk is the first one, byte for byte.
    assert again_cert.read_bytes() == cert_bytes
    assert again_key.read_bytes() == key_bytes


def test_the_generated_key_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    cert_path, key_path = ensure_certificate(tmp_path, names=())

    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert cert_path.is_file()


def test_two_concurrent_creators_leave_one_working_pair(tmp_path: Path) -> None:
    results: list[tuple[Path, Path]] = []
    errors: list[Exception] = []

    def create() -> None:
        try:
            results.append(ensure_certificate(tmp_path, names=()))
        except Exception as error:  # noqa: BLE001 — the test reads whatever the call raised
            errors.append(error)

    threads = [threading.Thread(target=create) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    cert_path, key_path = results[0]
    assert all(result == (cert_path, key_path) for result in results)
    # Whatever either creator wrote last, the pair on disk belongs together.
    certificate = x509.load_pem_x509_certificate(cert_path.read_bytes())
    key = load_pem_private_key(key_path.read_bytes(), password=None)
    assert public_bytes_of(certificate) == public_bytes_of(key)


# --------------------------------------------------------------------------
# serving_material — what ``wsim gateway serve`` runs with
# --------------------------------------------------------------------------


def test_serving_material_returns_the_configured_pair_when_both_files_are_given(
    tmp_path: Path,
) -> None:
    certfile, keyfile = tmp_path / "issued.pem", tmp_path / "issued.key"
    certfile.write_bytes(b"certificate")
    keyfile.write_bytes(b"key")

    cert_path, key_path = serving_material(certfile, keyfile, generated_dir=tmp_path / "generated")

    assert (cert_path, key_path) == (certfile, keyfile)


def test_serving_material_refuses_one_file_without_the_other(tmp_path: Path) -> None:
    only_cert = tmp_path / "cert.pem"
    only_cert.write_bytes(b"certificate")
    only_key = tmp_path / "key.pem"
    only_key.write_bytes(b"key")

    with pytest.raises(CertificateError) as cert_only:
        serving_material(only_cert, None, generated_dir=tmp_path)
    with pytest.raises(CertificateError) as key_only:
        serving_material(None, only_key, generated_dir=tmp_path)

    assert cert_only.value.error_code == "CERTIFICATE_ERROR"
    assert key_only.value.error_code == "CERTIFICATE_ERROR"


def test_serving_material_generates_into_the_directory_when_nothing_is_configured(
    tmp_path: Path,
) -> None:
    cert_path, key_path = serving_material(
        None, None, generated_dir=tmp_path / "tls", names=("gateway.example.org",)
    )

    assert (cert_path, key_path) == (tmp_path / "tls" / CERT_NAME, tmp_path / "tls" / KEY_NAME)
    assert cert_path.is_file() and key_path.is_file()


def test_serving_material_refuses_a_configured_file_that_is_missing(tmp_path: Path) -> None:
    keyfile = tmp_path / "issued.key"
    keyfile.write_bytes(b"key")

    with pytest.raises(CertificateError):
        serving_material(tmp_path / "nowhere.pem", keyfile, generated_dir=tmp_path)


def test_a_generated_certificate_in_an_unwritable_directory_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        with pytest.raises(CertificateError):
            ensure_certificate(locked, names=())
    finally:
        locked.chmod(0o700)


# --------------------------------------------------------------------------
# The serve command
# --------------------------------------------------------------------------


def test_the_serve_command_refuses_one_tls_file_without_the_other(
    runner: CliRunner, tmp_path: Path
) -> None:
    certfile = tmp_path / "cert.pem"
    certfile.write_bytes(b"certificate")

    result = runner.invoke(wsim(), ["gateway", "serve", "--tls-certfile", str(certfile)])

    assert result.exit_code == 1
    assert "CERTIFICATE_ERROR" in result.output


# --------------------------------------------------------------------------
# The client's trust of a self-signed deployment
# --------------------------------------------------------------------------


def test_a_client_trusts_the_generated_certificate_it_is_given_and_refuses_without_it(
    store: SqliteArtifactStore, executor: RunExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = make_service(store, executor=executor)
    token = make_access_token(store, make_user(store))
    with live_gateway(service) as live:
        monkeypatch.delenv(GATEWAY_CA_FILE_ENV, raising=False)

        with GatewayClient(live.url, verify=live.cert_path, token=token, timeout_s=30.0) as trusted:
            assert trusted.health().status == "ok"

        with (
            GatewayClient(live.url, timeout_s=30.0) as untrusted,
            pytest.raises(GatewayUnreachableError) as refused,
        ):
            untrusted.health()

    assert "certificate verify failed" in refused.value.message
    service.close()


def test_the_environment_names_the_certificate_authority_a_client_trusts(
    store: SqliteArtifactStore, executor: RunExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = make_service(store, executor=executor)
    token = make_access_token(store, make_user(store))
    with live_gateway(service) as live:
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(live.cert_path))

        with GatewayClient(live.url, token=token, timeout_s=30.0) as gateway:
            assert gateway.health().status == "ok"
    service.close()
