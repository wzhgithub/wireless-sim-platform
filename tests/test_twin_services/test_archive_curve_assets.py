"""An archived curve reaches the platform the way every measured asset does: through the assets
route, and through ``ingest_asset``, by the name of its ``DataAssetKind``."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from wsim.adapters import ArchiveCurveAdapter, adapter_for, ingest_asset
from wsim.contracts import BindingMap, DataAlignmentPolicy, DataAssetKind
from wsim.store import SqliteArtifactStore


def ns3_queue_archive(windows: int) -> list[dict[str, Any]]:
    """A wide table, one row per statistics window: an ns-3 run's queue model as it exports it."""
    return [
        {
            "window_index": index,
            "queue_depth_mb": round(1.0 + (index % 7) * 0.5, 3),
            "throughput_mbps": round(12.0 - (index % 5) * 0.25, 3),
        }
        for index in range(windows)
    ]


def test_an_archived_curve_is_uploaded_and_ingested_as_an_archive_curve_asset(
    as_alice: TestClient, tmp_path: Any, store: SqliteArtifactStore
) -> None:
    rows = json.dumps(ns3_queue_archive(250)).encode()

    uploaded = as_alice.post(
        "/api/v1/assets",
        data={
            "adapter": "archive_curve",
            "asset_id": "ns3-queue-250",
            "version": "1",
            "binding_map": "{}",
        },
        files={"file": ("ns3-queue-250.json", rows, "application/json")},
    )

    assert uploaded.status_code == 201, uploaded.text
    body = uploaded.json()
    assert body["kind"] == DataAssetKind.ARCHIVE_CURVE.value
    assert (body["asset_id"], body["version"], body["owner_user_id"]) == (
        "ns3-queue-250",
        "1",
        body["owner_user_id"],
    )

    # The same bytes through the one entry point the command line uses give the same asset:
    # one store keeps one copy of a content, so this one is made in a store of its own.
    raw = tmp_path / "ns3-queue-250.json"
    raw.write_bytes(rows)
    with SqliteArtifactStore(tmp_path / "command-line-store") as another:
        ingested = ingest_asset(
            adapter_for(DataAssetKind.ARCHIVE_CURVE),
            str(raw),
            "ns3-queue-250",
            "1",
            BindingMap(),
            DataAlignmentPolicy(),
            another,
        )

    assert isinstance(adapter_for(DataAssetKind.ARCHIVE_CURVE), ArchiveCurveAdapter)
    assert ingested.kind is DataAssetKind.ARCHIVE_CURVE
    assert ingested.sha256 == body["sha256"]


def test_an_upload_naming_no_adapter_is_refused_with_the_names_the_gateway_knows(
    as_alice: TestClient,
) -> None:
    uploaded = as_alice.post(
        "/api/v1/assets",
        data={"adapter": "no_such_adapter", "asset_id": "a", "version": "1", "binding_map": "{}"},
        files={"file": ("rows.json", b"[]", "application/json")},
    )

    assert uploaded.status_code == 404, uploaded.text
    assert "archive_curve" in uploaded.json()["details"]["known"]
