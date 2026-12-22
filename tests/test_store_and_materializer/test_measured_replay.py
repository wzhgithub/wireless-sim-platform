"""The official measured-replay ``Materialized Plugin``: a registered asset replayed as IR.

``wsim ingest`` turns a raw field export into a ``Collected Data Asset`` and the compiler refuses
nothing about a ``MEASURED_LOSS_TRACE`` scenario that binds it — but the reference engine reads
channel traces only from the ``BuildPlan``'s ``materialized_irs``, so a scenario without a
``Materialized Plugin`` that replays the asset always dies with ``DATA_GAP_FAIL_FAST``.
``plugins_examples.measured_replay`` is that plugin: it reads the bound asset through the
authoritative store's public seam and writes it out as the canonical ``Materialized IR``.

The store reaches the plugin through ``MaterializationRunner``: the registry is built before any
store exists, so the runner offers its store to a plugin that declares ``bind_store`` right before
the plugin runs (never on a cache hit).
"""

from __future__ import annotations

import pickle
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from plugins_examples.measured_replay import (
    MEASURED_REPLAY,
    MeasuredReplayPlugin,
    measured_replay_manifest,
)
from wsim.adapters import LinkLossOrSnrAdapter, PerBlerTableAdapter, ingest_asset
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    DataGapError,
    DeterministicRng,
    EnvironmentSpec,
    GapPolicy,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioSpec,
    SemanticValidationError,
    TrafficFlowSpec,
)
from wsim.contracts.enums import ChannelAuthorityMode
from wsim.materializer import (
    MaterializationRunner,
    ir_arrow_schema,
    read_ir_parquet,
    write_ir_parquet,
)
from wsim.runtime import packet_trace_uri, read_packet_trace_parquet
from wsim.scheduler import PluginCatalog, RunExecutor, official_plugins
from wsim.store import SeededRng, SqliteArtifactStore

from .conftest import build_plugin_manifest

MEASURED_LOSS_DB = 90.0
TX_POWER_DBM = 20.0
#: ``(center_hz, bandwidth_hz)`` of the measured link's band.
BAND = (2.4e9, 20e6)
SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
TRACE_COLUMNS = "timestamp,src_node_id,dst_node_id,src_interface_id,dst_interface_id,path_loss_db\n"


# ---------------------------------------------------------------------------
# Measured data, through the real adapters
# ---------------------------------------------------------------------------


def loss_trace_rows(loss_db: float, *, until_s: float = 0.5, step_s: float = 0.1) -> str:
    """A constant measured path loss sampled on a grid that covers the simulated time."""
    rows = [
        f"{t:g},node-a,node-b,port-0,port-1,{loss_db:g}\n"
        for t in [round(index * step_s, 6) for index in range(int(round(until_s / step_s)) + 1)]
    ]
    return TRACE_COLUMNS + "".join(rows)


def ingest_loss_trace(
    store: SqliteArtifactStore, directory: Path, asset_id: str
) -> CollectedDataAsset:
    """Ingest a raw loss-trace export through ``LinkLossOrSnrAdapter`` and register it."""
    raw = directory / f"{asset_id}.csv"
    raw.write_text(loss_trace_rows(MEASURED_LOSS_DB), encoding="utf-8")
    return ingest_asset(
        LinkLossOrSnrAdapter(),
        str(raw),
        asset_id,
        "1.0.0",
        BindingMap(
            raw_to_node_id={"node-a": "a", "node-b": "b"},
            raw_to_interface_id={"port-0": "rf0", "port-1": "rf0"},
        ),
        DataAlignmentPolicy(gap_policy=GapPolicy.FAIL_FAST),
        store,
    )


def ingest_per_table(
    store: SqliteArtifactStore, directory: Path, asset_id: str
) -> CollectedDataAsset:
    """Ingest a raw PER calibration table (``mcs,snr_db,per`` rows) through its adapter."""
    raw = directory / f"{asset_id}.csv"
    raw.write_text("mcs,snr_db,per\n2,-30.0,1.0\n2,10.0,0.0\n", encoding="utf-8")
    return ingest_asset(
        PerBlerTableAdapter(),
        str(raw),
        asset_id,
        "1.0.0",
        BindingMap(),
        DataAlignmentPolicy(),
        store,
    )


# ---------------------------------------------------------------------------
# The plugin behind the runner
# ---------------------------------------------------------------------------


def resolve(
    store: SqliteArtifactStore,
    asset: CollectedDataAsset,
    ir_kind: MaterializedIrKind,
    *,
    seed: int = 42,
    no_cache: bool = False,
) -> Any:
    """One ``resolve_or_materialize`` invocation of the official replay plugin on ``store``."""
    manifest = measured_replay_manifest(produces_ir_kind=ir_kind)
    artifact = MaterializationRunner(store).resolve_or_materialize(
        MeasuredReplayPlugin(),
        manifest,
        {"asset_id": asset.asset_id, "ir_kind": ir_kind.value},
        {asset.asset_id: asset},
        seed,
        no_cache=no_cache,
    )
    assert artifact.kind is ir_kind
    return artifact


def test_a_loss_trace_asset_materializes_into_a_canonical_channel_trace_tensor(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    asset = ingest_loss_trace(store, tmp_path, "loss-01")

    artifact = resolve(store, asset, MaterializedIrKind.CHANNEL_TRACE_TENSOR)

    assert artifact.cache_hit is False
    ir_id, path = artifact.ir_id, store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    assert ir_id.startswith("channel_trace_tensor:")
    table = read_ir_parquet(path, expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    assert table.column_names == list(schema.names)
    # The columns are the asset's: the measured loss, on the link the Binding Map resolved.
    assert table.column("path_loss_db").to_pylist() == [MEASURED_LOSS_DB] * table.num_rows
    assert table.column("sample_source").to_pylist() == ["measured"] * table.num_rows
    assert set(table.column("src_node_id").to_pylist()) == {"a"}
    assert set(table.column("dst_node_id").to_pylist()) == {"b"}
    assert table.column("sim_time_s").to_pylist() == [0.0, 0.1, 0.2, 0.3, 0.4, 0.5]


def test_the_same_invocation_is_a_cache_hit_the_second_time(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    asset = ingest_loss_trace(store, tmp_path, "loss-01")

    first = resolve(store, asset, MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    second = resolve(store, asset, MaterializedIrKind.CHANNEL_TRACE_TENSOR)

    assert first.cache_hit is False
    assert second.cache_hit is True
    assert (second.ir_id, second.artifact_sha256, second.cache_key_sha256) == (
        first.ir_id,
        first.artifact_sha256,
        first.cache_key_sha256,
    )


def test_a_per_bler_table_asset_materializes_into_a_per_lookup_table(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    asset = ingest_per_table(store, tmp_path, "per-01")
    assert asset.kind is DataAssetKind.PER_BLER_TABLE

    artifact = resolve(store, asset, MaterializedIrKind.PER_LOOKUP_TABLE)

    assert artifact.cache_hit is False
    path = store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    table = read_ir_parquet(path, expected_kind=MaterializedIrKind.PER_LOOKUP_TABLE)
    assert table.column_names == ["mcs", "snr_db", "per"]
    assert table.column("mcs").to_pylist() == [2, 2]
    assert table.column("snr_db").to_pylist() == [-30.0, 10.0]
    assert table.column("per").to_pylist() == [1.0, 0.0]


def test_replayed_measured_data_never_depends_on_the_materialization_seed(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    """The same asset under two seeds: different cache keys, byte-identical IR — nothing drawn."""
    asset = ingest_loss_trace(store, tmp_path, "loss-01")

    first = resolve(store, asset, MaterializedIrKind.CHANNEL_TRACE_TENSOR, seed=42)
    second = resolve(store, asset, MaterializedIrKind.CHANNEL_TRACE_TENSOR, seed=43)

    assert second.cache_hit is False and second.cache_key_sha256 != first.cache_key_sha256
    assert second.artifact_sha256 == first.artifact_sha256


def test_an_asset_file_altered_after_ingestion_is_refused_when_the_plugin_reads_it(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    asset = ingest_loss_trace(store, tmp_path, "loss-01")
    tampered = store.root / asset.uri
    raw = bytearray(tampered.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    tampered.write_bytes(bytes(raw))

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        resolve(store, asset, MaterializedIrKind.CHANNEL_TRACE_TENSOR)

    assert excinfo.value.http_status == 409


# ---------------------------------------------------------------------------
# The runner's optional bind_store hook
# ---------------------------------------------------------------------------


class _PerTableWriterPlugin:
    """A minimal ``MaterializedPlugin`` double that writes one valid PER table."""

    def __init__(self) -> None:
        self.bound: list[Any] = []
        self.seen_in_materialize: list[Any] = []

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        self.seen_in_materialize.append(self.bound[-1] if self.bound else None)
        table = pa.table({"mcs": pa.array([0], pa.int32()), "snr_db": [0.0], "per": [1.0]})
        path = out_dir / "per.parquet"
        write_ir_parquet(MaterializedIrKind.PER_LOOKUP_TABLE, table, path)
        return MaterializedIrKind.PER_LOOKUP_TABLE, path, "1.0"


class StoreRecordingPlugin(_PerTableWriterPlugin):
    """The double plus the ``bind_store`` hook, recording what it was handed."""

    def bind_store(self, store: Any) -> None:
        self.bound.append(store)


class PlainPlugin(_PerTableWriterPlugin):
    """The same double minus the hook: the runner must leave such a plugin alone."""


def test_the_runner_offers_its_store_to_a_plugin_that_declares_bind_store(
    store: SqliteArtifactStore,
) -> None:
    plugin = StoreRecordingPlugin()
    runner = MaterializationRunner(store)

    runner.resolve_or_materialize(
        plugin,
        build_plugin_manifest(produces_ir_kind=MaterializedIrKind.PER_LOOKUP_TABLE),
        {},
        {},
        42,
    )

    # The hook fired before the plugin ran, with the runner's own store, and only then.
    assert plugin.bound == [store]
    assert plugin.seen_in_materialize == [store]


def test_the_runner_leaves_a_plugin_without_bind_store_alone(
    store: SqliteArtifactStore,
) -> None:
    plugin = PlainPlugin()
    assert not hasattr(plugin, "bind_store")

    artifact = MaterializationRunner(store).resolve_or_materialize(
        plugin,
        build_plugin_manifest(produces_ir_kind=MaterializedIrKind.PER_LOOKUP_TABLE),
        {},
        {},
        42,
    )

    assert artifact.cache_hit is False and plugin.bound == []


def test_a_store_bound_on_one_thread_is_not_replaced_by_what_another_thread_binds(
    tmp_path: Path,
) -> None:
    """One instance serves every run of a host.

    A run that was given its store, and then lost the processor to a run materializing into
    another store, must still read its own asset through its own store.
    """
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with (
        SqliteArtifactStore(tmp_path / "store-a") as own_store,
        SqliteArtifactStore(tmp_path / "store-b") as other_store,
    ):
        asset = ingest_loss_trace(own_store, tmp_path, "loss-01")
        plugin = MeasuredReplayPlugin()
        other_bound = threading.Event()

        def other_run() -> None:
            plugin.bind_store(other_store)
            other_bound.set()

        plugin.bind_store(own_store)
        threading.Thread(target=other_run).start()
        assert other_bound.wait(timeout=30.0)  # this run lost the processor here

        kind, path, _ = plugin.materialize(
            {"asset_id": asset.asset_id},
            {asset.asset_id: asset},
            SeededRng(42, "measured-replay"),
            out_dir,
        )

    assert kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR
    table = read_ir_parquet(path, expected_kind=kind)
    assert set(table.column("path_loss_db").to_pylist()) == {MEASURED_LOSS_DB}


def test_a_bound_store_covers_exactly_the_materialize_call_that_follows_it(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    """Nothing keeps a store once the call it was bound for has run: a later call must be bound
    again, by the runner that makes it, instead of reading through a store that may be closed."""
    asset = ingest_loss_trace(store, tmp_path, "loss-01")
    plugin = MeasuredReplayPlugin()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    params = {"asset_id": asset.asset_id}
    upstream = {asset.asset_id: asset}

    plugin.bind_store(store)
    plugin.materialize(params, upstream, SeededRng(42, "measured-replay"), out_dir)

    with pytest.raises(SemanticValidationError) as refused:
        plugin.materialize(params, upstream, SeededRng(42, "measured-replay"), out_dir)
    assert refused.value.details["reason"] == "store_not_bound"


def test_the_plugin_travels_to_a_process_worker_and_arrives_unbound(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    """The default registry is pickled to every process worker of an experiment. A store bound in
    one process cannot travel: the copy must arrive without one and be bound by the worker's own
    runner."""
    asset = ingest_loss_trace(store, tmp_path, "loss-01")
    plugin = MeasuredReplayPlugin()
    plugin.bind_store(store)
    params = {"asset_id": asset.asset_id}
    upstream = {asset.asset_id: asset}

    copy = pickle.loads(pickle.dumps(plugin))

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(SemanticValidationError) as refused:
        copy.materialize(params, upstream, SeededRng(42, "measured-replay"), out_dir)
    assert refused.value.details["reason"] == "store_not_bound"
    artifact = MaterializationRunner(store).resolve_or_materialize(
        copy,
        measured_replay_manifest(produces_ir_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR),
        params,
        upstream,
        42,
    )
    assert artifact.cache_hit is False


# ---------------------------------------------------------------------------
# A run: the measured loss reaches the packets
# ---------------------------------------------------------------------------


def _interface(tx_slots: int) -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=BAND[0],
        bandwidth_hz=BAND[1],
        tx_power_dbm=TX_POWER_DBM,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0", params={}),
        protocol_stack=ModelSpecRef(
            type="mac.tdma.v1", version="1.0.0", params={**SLOT, "tx_slots": [tx_slots]}
        ),
        channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
    )


def measured_link(asset: CollectedDataAsset, *, with_replay: bool = True) -> ScenarioSpec:
    """``a -> b`` under ``MEASURED_LOSS_TRACE``, replaying ``asset`` through the official plugin."""
    binding = PluginBinding(
        instance_id="replay-measured-loss",
        plugin_id=MEASURED_REPLAY,
        plugin_version=measured_replay_manifest().version,
        params={
            "asset_id": asset.asset_id,
            "ir_kind": MaterializedIrKind.CHANNEL_TRACE_TENSOR.value,
        },
    )
    return ScenarioSpec(
        scenario_id="measured-link",
        duration_s=0.5,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(
                type="prop.passthrough.v1",
                version="1.0.0",
                params={"interference_coupling_exponent": 3.0},
            )
        ),
        node_profiles={
            "node-a": NodeProfile(
                profile_id="node-a",
                role=NodeRole.TERMINAL,
                mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0", params={}),
                interfaces=(_interface(0),),
            ),
            "node-b": NodeProfile(
                profile_id="node-b",
                role=NodeRole.TERMINAL,
                mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0", params={}),
                interfaces=(_interface(5),),
            ),
        },
        nodes={
            "a": HeterogeneousNodeSpec(
                node_id="a", profile_id="node-a", position_m=(0.0, 0.0, 1.5)
            ),
            "b": HeterogeneousNodeSpec(
                node_id="b", profile_id="node-b", position_m=(60.0, 0.0, 1.5)
            ),
        },
        logical_links={
            "a>b": LogicalLinkSpec(
                link_id="a>b",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
                link_role=LinkRole.ACCESS,
            )
        },
        traffic_flows={
            "victim": TrafficFlowSpec(
                flow_id="victim",
                src_node_id="a",
                dst_node_id="b",
                model=ModelSpecRef(
                    type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 10.0}
                ),
                start_s=0.0,
                stop_s=0.5,
                mcs=2,
            )
        },
        data_bindings=(
            DataBindingEntry(
                asset_id=asset.asset_id,
                asset_version=asset.version,
                binding_map=BindingMap(
                    raw_to_node_id={"node-a": "a", "node-b": "b"},
                    raw_to_interface_id={"port-0": "rf0", "port-1": "rf0"},
                ),
                alignment=DataAlignmentPolicy(gap_policy=GapPolicy.FAIL_FAST),
            ),
        ),
        plugin_bindings={"replay-measured-loss": binding} if with_replay else {},
        base_seed=42,
    )


def replay_catalog() -> PluginCatalog:
    """The official catalog with the measured-replay plugin added (the wiring under test)."""
    base = official_plugins()
    manifest = measured_replay_manifest()
    key = (manifest.plugin_id, manifest.version)
    return replace(
        base,
        manifests={**base.manifests, key: manifest},
        materialized_plugins={**base.materialized_plugins, key: MeasuredReplayPlugin()},
    )


def victim_records(store: SqliteArtifactStore, manifest: RunManifest) -> list[Any]:
    digest = manifest.artifact_checksums["packet_trace"]
    path = store.verify_file_sha256(packet_trace_uri(digest), digest)
    return [
        record for record in read_packet_trace_parquet(path) if record.lineage.flow_id == "victim"
    ]


def test_a_run_under_measured_loss_trace_carries_the_measured_loss(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    asset = ingest_loss_trace(store, tmp_path, "loss-01")
    executor = RunExecutor(plugins=replay_catalog())

    manifest = executor.run_scenario(measured_link(asset), store)

    records = victim_records(store, manifest)
    assert len({record.lineage.flow_packet_id for record in records}) == 5
    assert manifest.confidence_level.value == "hybrid_calibrated"
    assert manifest.metrics_summary.total_e2e_packets_sent == 5
    assert manifest.metrics_summary.total_e2e_packets_delivered == 5
    # The received power is the transmit power minus the trace's measured loss.
    assert {round(float(record.rx_power_dbm), 6) for record in records} == {
        round(TX_POWER_DBM - MEASURED_LOSS_DB, 6)
    }


def test_the_same_measured_link_without_the_replay_plugin_fails_fast_with_a_data_gap(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    asset = ingest_loss_trace(store, tmp_path, "loss-01")
    executor = RunExecutor(plugins=official_plugins())

    with pytest.raises(DataGapError) as excinfo:
        executor.run_scenario(measured_link(asset, with_replay=False), store)

    assert excinfo.value.error_code == "DATA_GAP_FAIL_FAST"
    assert excinfo.value.details["src"] == "iface:a:rf0"
    assert excinfo.value.details["dst"] == "iface:b:rf0"
