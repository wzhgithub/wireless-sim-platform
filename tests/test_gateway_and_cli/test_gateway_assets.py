"""Measured data through the console: upload and ingest, the asset listing, and the download.

A user uploads a raw export from the browser; the gateway ingests it with the same data
adapter, validation and canonical ingestion the ``wsim ingest`` command runs, and the
resulting Collected Data Asset belongs to that user: only they may list it, download it, or
bind it to a scenario — another user's asset is answered with 404, exactly like another
user's job, so whose assets exist is never revealed. An asset ingested from the command line
has no owner and belongs to the administrators, and an upload that is too large or malformed
leaves nothing in the store. An ingest leaves an audit record naming the user and the asset.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI

from wsim.contracts import CollectedDataAsset, DataAssetKind
from wsim.contracts.errors import ResourceNotFoundError
from wsim.contracts.models import ScenarioSpec
from wsim.gateway import ASGITransport, GatewayClient, create_gateway_app
from wsim.gateway.service import GatewayService
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import VENDOR_BINDING, VENDOR_CSV, make_access_token, make_user

#: The measured loss trace the ``measured_link_replay`` example replays, and its Binding Map.
REPO_ROOT = Path(__file__).resolve().parents[2]
MEASURED_CSV = REPO_ROOT / "scenarios_examples" / "data" / "measured_loss_trace.csv"
MEASURED_BINDING: dict[str, Any] = yaml.safe_load(
    (REPO_ROOT / "scenarios_examples" / "data" / "measured_loss_trace_binding.yaml").read_text(
        encoding="utf-8"
    )
)
MEASURED_SCENARIO = ScenarioSpec.model_validate(
    yaml.safe_load((REPO_ROOT / "scenarios_examples" / "measured_link_replay.yaml").read_text())
)

#: The ``assets`` table exactly as the schema defined it before the owner column existed.
OLD_ASSETS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    uri TEXT NOT NULL,
    schema_version TEXT NOT NULL DEFAULT '1.0',
    has_ref_signal_s INTEGER NOT NULL DEFAULT 0,
    has_noise_plus_interference INTEGER NOT NULL DEFAULT 0,
    has_full_psd INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (asset_id, version)
);
"""


def _bearer_client(app: FastAPI, store: SqliteArtifactStore, user: UserRecord) -> httpx.Client:
    """An HTTP client presenting ``user``'s access token: how the console's browser talks."""
    return httpx.Client(
        transport=ASGITransport(app),
        base_url="https://console.test",
        headers={"Authorization": f"Bearer {make_access_token(store, user)}"},
    )


def _typed_client(app: FastAPI, store: SqliteArtifactStore, user: UserRecord) -> GatewayClient:
    return GatewayClient.over_asgi(app, token=make_access_token(store, user))


@pytest.fixture
def app(service: GatewayService) -> FastAPI:
    """The gateway application over the shared store, with the default upload limit."""
    return create_gateway_app(service=service)


@pytest.fixture
def uploader(app: FastAPI, store: SqliteArtifactStore, user: UserRecord) -> Iterator[httpx.Client]:
    """The user who uploads the measured trace, as the console's browser speaks HTTP."""
    with _bearer_client(app, store, user) as client:
        yield client


@pytest.fixture
def colleague(store: SqliteArtifactStore) -> UserRecord:
    """A second ordinary user, who owns nothing on this store."""
    return make_user(store, username="colleague")


@pytest.fixture
def colleague_client(
    app: FastAPI, store: SqliteArtifactStore, colleague: UserRecord
) -> Iterator[httpx.Client]:
    with _bearer_client(app, store, colleague) as client:
        yield client


@pytest.fixture
def admin_client(
    app: FastAPI, store: SqliteArtifactStore, admin: UserRecord
) -> Iterator[httpx.Client]:
    """An administrator, who may use an asset that has no owner."""
    with _bearer_client(app, store, admin) as client:
        yield client


def upload(
    client: httpx.Client,
    csv: bytes = MEASURED_CSV.read_bytes(),
    *,
    adapter: str = "link_loss_or_snr",
    asset_id: str = "measured-link-loss",
    version: str = "1.0.0",
    binding: dict[str, Any] | None = None,
    **fields: str,
) -> httpx.Response:
    """POST the raw export to ``/api/v1/assets`` the way the console's upload form does."""
    data = {
        "adapter": adapter,
        "asset_id": asset_id,
        "version": version,
        "binding_map": json.dumps(MEASURED_BINDING if binding is None else binding),
    }
    data.update(fields)
    return client.post("/api/v1/assets", files={"file": ("trace.csv", csv, "text/csv")}, data=data)


# --------------------------------------------------------------------------
# upload and ingest
# --------------------------------------------------------------------------


def test_an_upload_ingests_exactly_as_wsim_ingest_would(
    uploader: httpx.Client, store: SqliteArtifactStore, user: UserRecord, runner: Any
) -> None:
    """The same bytes through the gateway and through ``wsim ingest`` give the same asset."""
    response = upload(uploader)

    assert response.status_code == 201, response.text
    summary = response.json()
    assert summary["asset_id"] == "measured-link-loss"
    assert summary["version"] == "1.0.0"
    assert summary["kind"] == "link_loss_or_snr"
    assert summary["owner_user_id"] == user.user_id
    assert len(summary["sha256"]) == 64
    assert summary["created_at"]

    # The command line ingests the very same export: one immutable asset, one digest.
    from wsim.cli.main import app as cli

    result = runner.invoke(
        cli,
        [
            "ingest",
            str(MEASURED_CSV),
            "--adapter",
            "link_loss_or_snr",
            "--asset-id",
            "measured-link-loss",
            "--version",
            "1.0.0",
            "--binding",
            json.dumps(MEASURED_BINDING),
            "--store-root",
            str(store.root),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["sha256"] == summary["sha256"]

    listed = uploader.get("/api/v1/assets")
    assert [asset["sha256"] for asset in listed.json()] == [summary["sha256"]]


def test_a_measured_replay_scenario_that_binds_the_upload_validates_and_runs(
    app: FastAPI, store: SqliteArtifactStore, user: UserRecord, uploaded: dict[str, Any]
) -> None:
    """The uploaded trace backs the measured-replay example: it validates, then it runs."""
    with _typed_client(app, store, user) as gateway:
        validated = gateway.validate(MEASURED_SCENARIO)
        assert validated.valid, validated.error

        job = gateway.submit_scenario(MEASURED_SCENARIO)
        assert gateway.wait_for_job(job.job_id, timeout_s=300.0).status.value == "succeeded"


def test_the_upload_says_whether_a_measured_sinr_trace_can_use_it(uploader: httpx.Client) -> None:
    """The vendor log carries S(t) and N+I throughout: exactly what a MEASURED_SINR_TRACE adds
    a delta PSD over; the loss-only trace does not."""
    vendor = upload(
        uploader,
        VENDOR_CSV.encode("utf-8"),
        adapter="plugins_examples.vendor_telemetry",
        asset_id="vendor-link-01",
        binding=VENDOR_BINDING,
    )
    loss_only = upload(uploader)

    assert vendor.status_code == 201, vendor.text
    assert vendor.json()["usable_as_measured_sinr_trace"] is True
    assert loss_only.json()["usable_as_measured_sinr_trace"] is False


def test_a_repeated_upload_of_the_same_asset_is_the_same_asset(uploader: httpx.Client) -> None:
    """Ingestion is idempotent, as on the command line: one entry, whatever was uploaded when."""
    first = upload(uploader)
    second = upload(uploader)

    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["sha256"] == second.json()["sha256"]
    assert len(uploader.get("/api/v1/assets").json()) == 1


def test_an_upload_whose_content_is_already_another_users_is_refused_without_naming_theirs(
    uploader: httpx.Client, colleague_client: httpx.Client
) -> None:
    """The platform keeps one copy of a file: the same bytes are one asset, whoever uploads them.

    A second user who uploads those bytes under their own id is refused, because the asset the
    bytes make is the first user's. The refusal must not tell them whose it is: everywhere else
    another user's records are indistinguishable from unknown ones, and a message naming the
    other user's asset id would reveal a record of theirs.
    """
    first = upload(uploader, asset_id="first-users-loss")
    assert first.status_code == 201, first.text

    refused = upload(colleague_client, asset_id="second-users-loss")

    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["error_code"] == "ARTIFACT_INTEGRITY_ERROR"
    # The uploader learns that their upload collides with an asset they may not use, and
    # nothing about it: not its id, not its version, not who owns it.
    assert body["details"]["reason"] == "duplicate_content"
    assert body["details"]["asset_id"] == "second-users-loss"
    assert "first-users-loss" not in refused.text
    assert "measured-link-loss" not in refused.text
    # Their own id and version were not taken by the refusal.
    listed = colleague_client.get("/api/v1/assets").json()
    assert [asset["asset_id"] for asset in listed] == []


def test_a_refusal_to_take_over_another_users_asset_id_names_nothing_of_theirs(
    uploader: httpx.Client, colleague_client: httpx.Client, store: SqliteArtifactStore
) -> None:
    """The other collision: the same id and version, with different content.

    The platform's asset versions are immutable, so the second user may not replace the first
    user's asset under the same name; they are told the name is taken, and not by whom.
    """
    assert upload(uploader, asset_id="shared-name").status_code == 201
    other = (
        b"timestamp,src_node_id,dst_node_id,src_interface_id,dst_interface_id,path_loss_db\n"
        b"0.0,node-a,node-b,port-0,port-1,95.0\n"
    )

    refused = upload(colleague_client, asset_id="shared-name", csv=other)

    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["details"]["reason"] == "asset_owner_conflict"
    assert body["details"]["asset_id"] == "shared-name"
    assert "already registered as another user's asset" not in refused.text


def test_a_malformed_export_is_refused_with_the_adapter_s_error(
    uploader: httpx.Client, store: SqliteArtifactStore
) -> None:
    """A vendor log without its RSSI column is the adapter's own typed refusal (400)."""
    malformed = b"time_ms,radio_a,radio_b,port_a,port_b,noise_dbm\n0,BS-1,MS-7,0,2,-101.2\n"
    response = upload(
        uploader,
        malformed,
        adapter="plugins_examples.vendor_telemetry",
        asset_id="broken",
        binding=VENDOR_BINDING,
    )

    assert response.status_code == 400
    envelope = response.json()
    assert envelope["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert envelope["details"]["missing_columns"] == ["rssi_dbm"]
    assert store.list_assets() == []


def test_a_binding_map_that_is_not_json_is_refused(uploader: httpx.Client) -> None:
    response = upload(uploader, binding_map="node-a -> a")

    assert response.status_code == 400
    assert response.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"


def test_an_upload_over_the_limit_is_refused_and_leaves_nothing(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord
) -> None:
    """The gateway refuses an oversized export before anything of it reaches the store."""
    app = create_gateway_app(service=service, max_upload_bytes=16)
    with _bearer_client(app, store, user) as uploader:
        response = upload(uploader)

    assert response.status_code == 400
    envelope = response.json()
    assert envelope["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert envelope["details"]["reason"] == "file_too_large"
    assert envelope["details"]["limit_bytes"] == 16
    assert store.list_assets() == []


def test_an_unknown_adapter_is_refused(uploader: httpx.Client, store: SqliteArtifactStore) -> None:
    response = upload(uploader, adapter="vendor_excel_2003")

    assert response.status_code == 404
    envelope = response.json()
    assert envelope["error_code"] == "RESOURCE_NOT_FOUND"
    known = envelope["details"]["known"]
    assert "link_loss_or_snr" in known
    # The ephemeris adapter is the platform's own and is of a kind the Digital Twin added, so it
    # stands in both registries the list is read from; it is named once, as every adapter is.
    assert known.count("ephemeris") == 1
    assert len(known) == len(set(known))
    assert store.list_assets() == []


# --------------------------------------------------------------------------
# ownership
# --------------------------------------------------------------------------


def test_the_uploader_lists_and_downloads_their_asset(
    uploader: httpx.Client, uploaded: dict[str, Any]
) -> None:
    listed = uploader.get("/api/v1/assets")

    assert [asset["asset_id"] for asset in listed.json()] == ["measured-link-loss"]

    download = uploader.get("/api/v1/assets/measured-link-loss/versions/1.0.0/file")
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/octet-stream"
    assert ".parquet" in download.headers["content-disposition"]
    assert hashlib.sha256(download.content).hexdigest() == uploaded["sha256"]


def test_another_user_is_answered_404_for_the_listing_the_download_and_a_scenario(
    app: FastAPI,
    store: SqliteArtifactStore,
    colleague_client: httpx.Client,
    colleague: UserRecord,
    uploaded: dict[str, Any],
) -> None:
    """Another user's asset is not found to them, in the listing, the download, and use."""
    assert colleague_client.get("/api/v1/assets").json() == []
    download = colleague_client.get("/api/v1/assets/measured-link-loss/versions/1.0.0/file")
    assert download.status_code == 404

    with _typed_client(app, store, colleague) as gateway:
        # A 404, like another user's job: the dry run refuses before anything compiles,
        # and the submission raises the same typed error.
        with pytest.raises(ResourceNotFoundError) as refused_validate:
            gateway.validate(MEASURED_SCENARIO)
        assert refused_validate.value.http_status == 404

        with pytest.raises(ResourceNotFoundError) as refused:
            gateway.submit_scenario(MEASURED_SCENARIO)
        assert refused.value.http_status == 404


def test_an_administrator_may_use_an_asset_that_has_no_owner(
    app: FastAPI,
    store: SqliteArtifactStore,
    user: UserRecord,
    admin_client: httpx.Client,
    admin: UserRecord,
) -> None:
    """A command-line ingest has no owner: the administrators' asset, usable by them alone."""
    # Ingest exactly as ``wsim ingest`` does — no owner, no gateway involved.
    uri, digest = store.put_bytes("assets", b"unowned trace bytes", ".parquet")
    asset = CollectedDataAsset(
        asset_id="unowned-link",
        version="1.0.0",
        kind=DataAssetKind.LINK_LOSS_OR_SNR,
        uri=uri,
        sha256=digest,
        has_reference_signal_power_s=True,
        has_noise_plus_interference=True,
    )
    store.register_asset(asset)
    unowned_scenario = _scenario_binding(asset)

    listed = admin_client.get("/api/v1/assets")
    assert [entry["owner_user_id"] for entry in listed.json()] == [None]
    assert admin_client.get("/api/v1/assets/unowned-link/versions/1.0.0/file").status_code == 200

    with _typed_client(app, store, admin) as gateway:
        assert gateway.validate(unowned_scenario).valid is True

    # An ordinary user neither lists, downloads, nor uses it.
    with _bearer_client(app, store, user) as outsider:
        assert outsider.get("/api/v1/assets").json() == []
        assert outsider.get("/api/v1/assets/unowned-link/versions/1.0.0/file").status_code == 404
    with _typed_client(app, store, user) as gateway:
        with pytest.raises(ResourceNotFoundError) as refused:
            gateway.validate(unowned_scenario)
        assert refused.value.http_status == 404


def _scenario_binding(asset: CollectedDataAsset) -> Any:
    from wsim.contracts import ChannelAuthorityMode

    from .support import measured_link

    return measured_link(ChannelAuthorityMode.MEASURED_SINR_TRACE, asset)


# --------------------------------------------------------------------------
# audit
# --------------------------------------------------------------------------


def test_the_ingest_left_an_audit_record_naming_the_user_and_the_asset(
    uploader: httpx.Client,
    store: SqliteArtifactStore,
    user: UserRecord,
    uploaded: dict[str, Any],
) -> None:
    records = store.list_audit(user_id=user.user_id, action="ingest_asset", limit=10)

    assert len(records) == 1
    record = records[0]
    assert record.outcome == "success"
    assert record.detail["asset_id"] == "measured-link-loss"
    assert record.detail["version"] == "1.0.0"
    assert record.detail["kind"] == "link_loss_or_snr"
    assert record.detail["sha256"] == uploaded["sha256"]


# --------------------------------------------------------------------------
# the store's upgrade
# --------------------------------------------------------------------------


def test_a_database_from_before_the_owner_column_gains_no_owner(tmp_path: Path) -> None:
    """A store created by the earlier schema opens, and its assets still have no owner."""
    old_database = tmp_path / "authority.sqlite3"
    connection = sqlite3.connect(old_database)
    connection.executescript(OLD_ASSETS_TABLE_SQL)
    connection.execute(
        "INSERT INTO assets (asset_id, version, kind, sha256, uri, metadata_json)"
        " VALUES ('old-asset', '1.0.0', 'link_loss_or_snr', ?, 'objects/assets/old.parquet', '{}')",
        ("a" * 64,),
    )
    connection.commit()
    connection.close()

    with SqliteArtifactStore(tmp_path) as store:
        assert store.get_asset_record("old-asset", "1.0.0").owner_user_id is None

        uri, digest = store.put_bytes("assets", b"bytes", ".parquet")
        store.register_asset(
            CollectedDataAsset(
                asset_id="new-asset",
                version="1.0.0",
                kind=DataAssetKind.LINK_LOSS_OR_SNR,
                uri=uri,
                sha256=digest,
            )
        )
        assert store.get_asset_record("new-asset", "1.0.0").owner_user_id is None


# --------------------------------------------------------------------------
# fixtures shared by several tests
# --------------------------------------------------------------------------


@pytest.fixture
def uploaded(uploader: httpx.Client) -> dict[str, Any]:
    """The asset the measured trace became: uploaded once, asserted to have worked."""
    response = upload(uploader)
    assert response.status_code == 201, response.text
    summary: dict[str, Any] = response.json()
    return summary
