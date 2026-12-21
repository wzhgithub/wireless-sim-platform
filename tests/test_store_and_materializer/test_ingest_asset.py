"""Boundary tests for seam S3: ``ingest_asset(adapter, raw_uri, asset_id, version, …, store)``."""

from __future__ import annotations

from typing import Any

import pyarrow.parquet as pq
import pytest

from wsim.adapters import (
    InterferencePsdAdapter,
    LinkLossOrSnrAdapter,
    PerBlerTableAdapter,
    TrajectoryAttitudeAdapter,
    ingest_asset,
)
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    CollectedDataAsset,
    DataAdapterPlugin,
    DataAlignmentPolicy,
    DataAssetKind,
    DataGapError,
    GapPolicy,
    ResourceNotFoundError,
)
from wsim.store import SqliteArtifactStore

from .conftest import RawFiles

# Static proof (checked by mypy) that every adapter satisfies the frozen protocol.
_TRAJECTORY_IS_DATA_ADAPTER: type[DataAdapterPlugin] = TrajectoryAttitudeAdapter
_LINK_IS_DATA_ADAPTER: type[DataAdapterPlugin] = LinkLossOrSnrAdapter
_PSD_IS_DATA_ADAPTER: type[DataAdapterPlugin] = InterferencePsdAdapter
_PER_IS_DATA_ADAPTER: type[DataAdapterPlugin] = PerBlerTableAdapter

NODE_BINDING = BindingMap(raw_to_node_id={"DEV-7": "n7", "DEV-8": "n8", "GNB-1": "n1"})
HOLD_LAST = DataAlignmentPolicy(gap_policy=GapPolicy.HOLD_LAST)

# One sample per second on two nodes, so that no gap policy has to step in.
CONTIGUOUS_ROWS: list[dict[str, Any]] = [
    {"timestamp": 0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 2.0, "z_m": 0.0},
    {"timestamp": 1, "node_id": "DEV-7", "x_m": 1.5, "y_m": 2.0, "z_m": 0.0},
    {"timestamp": 0, "node_id": "DEV-8", "x_m": 5.0, "y_m": 5.0, "z_m": 1.0},
    {"timestamp": 1, "node_id": "DEV-8", "x_m": 5.5, "y_m": 5.0, "z_m": 1.0},
]
LINK_ROWS = [
    {
        "timestamp": 0,
        "src_node_id": "DEV-7",
        "dst_node_id": "GNB-1",
        "sinr_db": 12.0,
        "ref_signal_power_dbm": -72.0,
        "noise_plus_interference_dbm": -84.0,
    },
    {
        "timestamp": 1,
        "src_node_id": "DEV-7",
        "dst_node_id": "GNB-1",
        "sinr_db": 9.5,
        "ref_signal_power_dbm": -74.5,
        "noise_plus_interference_dbm": -84.0,
    },
]
PSD_ROWS = [
    {"timestamp": 0, "node_id": "DEV-7", "freq_hz": 2.40e9, "psd_dbm_per_hz": -100.0},
    {"timestamp": 0, "node_id": "DEV-7", "freq_hz": 2.42e9, "psd_dbm_per_hz": -99.0},
    {"timestamp": 1, "node_id": "DEV-7", "freq_hz": 2.40e9, "psd_dbm_per_hz": -101.0},
    {"timestamp": 1, "node_id": "DEV-7", "freq_hz": 2.42e9, "psd_dbm_per_hz": -98.5},
]
PER_ROWS = [
    {"mcs": mcs, "snr_db": snr, "per": per}
    for mcs, snr, per in [(0, 0.0, 1.0), (0, 5.0, 0.5), (1, 0.0, 1.0), (1, 5.0, 0.6)]
]


def _ingest(
    store: SqliteArtifactStore,
    adapter: DataAdapterPlugin,
    raw_uri: str,
    asset_id: str,
    binding: BindingMap,
    policy: DataAlignmentPolicy,
) -> CollectedDataAsset:
    return ingest_asset(adapter, raw_uri, asset_id, "1", binding, policy, store)


# ---------------------------------------------------------------------------
# the seam
# ---------------------------------------------------------------------------


def test_ingest_asset_converts_stages_and_registers_the_asset(
    store: SqliteArtifactStore, raw: RawFiles
) -> None:
    asset = _ingest(
        store,
        TrajectoryAttitudeAdapter(),
        raw.csv("traj", CONTIGUOUS_ROWS),
        "mobility",
        NODE_BINDING,
        HOLD_LAST,
    )

    assert asset.asset_id == "mobility" and asset.version == "1"
    assert asset.kind is DataAssetKind.TRAJECTORY_ATTITUDE
    # The asset now lives in the content-addressed store, not in a staging directory.
    assert asset.uri.startswith("objects/assets/") and asset.uri.endswith(".parquet")
    assert store.get_asset("mobility", "1") == asset
    stored = store.verify_file_sha256(asset.uri, asset.sha256)
    table = pq.read_table(stored)
    assert sorted(table.column("node_id").to_pylist()) == ["n7", "n7", "n8", "n8"]
    assert table.schema.metadata[b"wsim.asset_kind"] == b"trajectory_attitude"


@pytest.mark.parametrize(
    ("adapter", "rows", "expected_kind", "expected_flags"),
    [
        (
            TrajectoryAttitudeAdapter(),
            CONTIGUOUS_ROWS,
            DataAssetKind.TRAJECTORY_ATTITUDE,
            (False, False, False),
        ),
        (LinkLossOrSnrAdapter(), LINK_ROWS, DataAssetKind.LINK_LOSS_OR_SNR, (True, True, False)),
        (InterferencePsdAdapter(), PSD_ROWS, DataAssetKind.INTERFERENCE_PSD, (False, False, False)),
        (PerBlerTableAdapter(), PER_ROWS, DataAssetKind.PER_BLER_TABLE, (False, False, False)),
    ],
    ids=["trajectory", "link", "interference_psd", "per_bler"],
)
def test_every_asset_kind_round_trips_through_the_store_with_its_flags(
    store: SqliteArtifactStore,
    raw: RawFiles,
    adapter: DataAdapterPlugin,
    rows: list[dict[str, Any]],
    expected_kind: DataAssetKind,
    expected_flags: tuple[bool, bool, bool],
) -> None:
    asset = _ingest(store, adapter, raw.json("asset", rows), "asset", NODE_BINDING, HOLD_LAST)

    reloaded = SqliteArtifactStore(store.root)
    try:
        stored = reloaded.get_asset("asset", "1")
    finally:
        reloaded.close()
    assert stored == asset
    assert stored.kind is expected_kind
    assert (
        stored.has_reference_signal_power_s,
        stored.has_noise_plus_interference,
        stored.has_full_psd,
    ) == expected_flags


def test_ingesting_the_same_raw_data_again_is_idempotent(
    store: SqliteArtifactStore, raw: RawFiles
) -> None:
    adapter = PerBlerTableAdapter()
    first = _ingest(store, adapter, raw.csv("per", PER_ROWS), "per", BindingMap(), HOLD_LAST)
    second = _ingest(store, adapter, raw.json("per", PER_ROWS), "per", BindingMap(), HOLD_LAST)

    assert (second.sha256, second.uri) == (first.sha256, first.uri)
    assert store.get_asset("per", "1") == first


def test_ingesting_different_content_under_the_same_version_is_refused(
    store: SqliteArtifactStore, raw: RawFiles
) -> None:
    original = _ingest(
        store, PerBlerTableAdapter(), raw.csv("per", PER_ROWS), "per", BindingMap(), HOLD_LAST
    )
    changed = [
        *PER_ROWS,
        {"mcs": 2, "snr_db": 0.0, "per": 1.0},
        {"mcs": 2, "snr_db": 5.0, "per": 0.2},
    ]

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        _ingest(
            store, PerBlerTableAdapter(), raw.csv("per2", changed), "per", BindingMap(), HOLD_LAST
        )

    assert excinfo.value.http_status == 409
    assert store.get_asset("per", "1") == original


def test_a_failing_adapter_leaves_nothing_registered(
    store: SqliteArtifactStore, raw: RawFiles
) -> None:
    # DEV-7 samples t = 0, 1, 3: one sample is missing at its own 1 s cadence.
    gappy = [
        CONTIGUOUS_ROWS[0],
        CONTIGUOUS_ROWS[1],
        {**CONTIGUOUS_ROWS[1], "timestamp": 3},
        *CONTIGUOUS_ROWS[2:],
    ]

    with pytest.raises(DataGapError):
        _ingest(
            store,
            TrajectoryAttitudeAdapter(),
            raw.csv("traj", gappy),
            "mobility",
            NODE_BINDING,
            DataAlignmentPolicy(),  # FAIL_FAST
        )

    with pytest.raises(ResourceNotFoundError):
        store.get_asset("mobility", "1")


def test_an_adapter_that_misreports_its_digest_is_refused(
    store: SqliteArtifactStore, raw: RawFiles
) -> None:
    class LyingAdapter(TrajectoryAttitudeAdapter):
        def convert(self, raw_uri, asset_id, version, binding, policy, out_dir):  # type: ignore[no-untyped-def]
            asset = super().convert(raw_uri, asset_id, version, binding, policy, out_dir)
            return asset.model_copy(update={"sha256": "0" * 64})

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        _ingest(
            store,
            LyingAdapter(),
            raw.csv("traj", CONTIGUOUS_ROWS),
            "mobility",
            NODE_BINDING,
            HOLD_LAST,
        )

    assert excinfo.value.http_status == 409
    with pytest.raises(ResourceNotFoundError):
        store.get_asset("mobility", "1")
