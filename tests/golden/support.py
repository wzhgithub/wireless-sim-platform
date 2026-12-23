"""Scenarios, measured data and harnesses of the end-to-end golden suite (GC-1 ~ GC-7).

The golden cases run the whole platform: a raw field export becomes a ``Collected Data Asset``
through a real ``DataAdapterPlugin``, a ``ScenarioSpec`` is compiled against the authoritative
store, runs execute on the reference engine — one at a time, as a sweep through the
``ExperimentScheduler``, or as jobs of the Remote Job Gateway — and the results are read back from
the traces the runner archived. Nothing here replaces a part of the platform: the only additions
are a ``Materialized Plugin`` that replays a registered asset as the ``Materialized IR`` the engine
reads (GC-3), and the named doubles that count or hold on purpose.
"""

from __future__ import annotations

import math
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import uvicorn
import yaml

from plugins_examples import PATCH_ANTENNA
from plugins_examples.control_policies import PerTargetMarlPowerPolicy
from plugins_examples.patch_antenna import DirectionalPatchAntennaPlugin
from plugins_examples.scenario_generator import MeshScenarioGenerator
from wsim.adapters import LinkLossOrSnrAdapter, PerBlerTableAdapter, ingest_asset
from wsim.contracts import (
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ControlAction,
    ControlReplayEntry,
    ControlScope,
    DataAlignmentPolicy,
    DataBindingEntry,
    DeterministicRng,
    EngineCapabilityManifest,
    EnvironmentSpec,
    ExecutionIsolation,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PacketEventRecord,
    PluginBinding,
    PluginKind,
    PluginManifest,
    PresetRef,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    SimViewSnapshot,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.enums import CpuArch, GapPolicy
from wsim.contracts.protocols import ReadOnlyBlackboard
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.gateway import GatewayService, create_gateway_app, ensure_certificate, identity
from wsim.gateway.passwords import hash_password
from wsim.gpu_pool import PolicyFactory
from wsim.materializer import MaterializationRunner
from wsim.materializer.ir_formats import ir_arrow_schema, write_ir_parquet
from wsim.runtime import (
    packet_trace_uri,
    read_control_replay_parquet,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
)
from wsim.scheduler import PluginCatalog, RunExecutor, official_plugins
from wsim.store import SeededRng, SqliteArtifactStore
from wsim.store.identity import UserRecord

VERSION = "1.0.0"
PRIMITIVE_VERSION = "1.0.0"
#: ``(center_hz, bandwidth_hz)``: the access band the victims and the jammer share.
ACCESS_BAND = (2.4e9, 20e6)
#: A victim band clear of a jammer on ``[2.39, 2.41] GHz``.
HOP_BAND = (2.43e9, 20e6)
BACKHAUL_BAND = (5.8e9, 40e6)
SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
#: A control request budget a loaded host cannot lose to thread scheduling alone.
LENIENT_MS = 5000
MARL = ("plugins_examples.per_target_marl_power", VERSION)
PATCH = (PATCH_ANTENNA, VERSION)
#: ``plugin_id@version`` of the official comparison analyzer, as reports are keyed.
ANALYZER = "plugins_examples.comparison_analyzer@1.0.0"
#: The compute host the dual-host cases simulate: x86_64 with an RTX 5090.
COMPUTE_HOST: dict[str, Any] = {
    "host_arch": CpuArch.LINUX_AMD64,
    "gpu_model": "NVIDIA GeForce RTX 5090",
}
#: ``submitted_host`` the authoring workstation names itself by.
AUTHORING_HOST = "dgx-spark"


# --------------------------------------------------------------------------
# Scenario building blocks
# --------------------------------------------------------------------------


def model(model_type: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=model_type, version=PRIMITIVE_VERSION, params=params)


def interface(
    interface_id: str = "rf0",
    band: tuple[float, float] = ACCESS_BAND,
    *,
    tx_power_dbm: float = 20.0,
    stack: str = "mac.tdma.v1",
    stack_params: Mapping[str, Any] | None = None,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
    per_table_ref: str | None = None,
) -> RadioInterfaceSpec:
    center_hz, bandwidth_hz = band
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=center_hz,
        bandwidth_hz=bandwidth_hz,
        tx_power_dbm=tx_power_dbm,
        antenna=model(antenna, **dict(antenna_params or {})),
        protocol_stack=model(stack, **dict(stack_params or {})),
        channel_mode=channel_mode,
        per_table_ref=per_table_ref,
    )


def profile(profile_id: str, role: NodeRole, *interfaces: RadioInterfaceSpec) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=model("mob.static.v1"),
        interfaces=interfaces if interfaces else (interface(),),
    )


def terminal_profile(profile_id: str = "terminal", **kwargs: Any) -> NodeProfile:
    return profile(profile_id, NodeRole.TERMINAL, interface(**kwargs))


def jammer_profile(
    *, band: tuple[float, float] = ACCESS_BAND, width_hz: float = 20e6
) -> NodeProfile:
    """A barrage jammer: the transmit-only MAC a ``JAMMER`` node must mount."""
    return profile(
        "jammer",
        NodeRole.JAMMER,
        interface(
            "rf0",
            (band[0], width_hz),
            tx_power_dbm=30.0,
            stack="mac.tx_only.v1",
            stack_params={},
        ),
    )


class ScenarioBuilder:
    """Fluent builder of a scenario whose primitives all come from the reference manifest."""

    def __init__(self, scenario_id: str, *, duration_s: float = 1.0) -> None:
        self.scenario_id = scenario_id
        self.duration_s = duration_s
        self.propagation = model("prop.log_distance.v1", exponent=3.0)
        self.profiles: dict[str, NodeProfile] = {}
        self.nodes: dict[str, HeterogeneousNodeSpec] = {}
        self.links: dict[str, LogicalLinkSpec] = {}
        self.flows: dict[str, TrafficFlowSpec] = {}
        self.jammers: dict[str, JammerSpec] = {}
        self.bindings: dict[str, PluginBinding] = {}
        self.data_bindings: list[DataBindingEntry] = []
        self.preset_refs: list[PresetRef] = []
        self.pruning: dict[str, Any] = {}

    def with_profiles(self, *profiles: NodeProfile) -> ScenarioBuilder:
        for item in profiles:
            self.profiles[item.profile_id] = item
        return self

    def with_node(
        self, node_id: str, profile_id: str, position: tuple[float, float, float]
    ) -> ScenarioBuilder:
        self.nodes[node_id] = HeterogeneousNodeSpec(
            node_id=node_id, profile_id=profile_id, position_m=position
        )
        return self

    def with_link(
        self, src: str, dst: str, *, src_interface: str = "rf0", dst_interface: str = "rf0"
    ) -> ScenarioBuilder:
        name = f"{src}>{dst}"
        self.links[name] = LogicalLinkSpec(
            link_id=name,
            src_node_id=src,
            src_interface_id=src_interface,
            dst_node_id=dst,
            dst_interface_id=dst_interface,
            link_role=LinkRole.ACCESS,
        )
        return self

    def with_flow(
        self, flow_id: str, src: str, dst: str, *, rate_pps: float = 10.0, mcs: int = 2
    ) -> ScenarioBuilder:
        self.flows[flow_id] = TrafficFlowSpec(
            flow_id=flow_id,
            src_node_id=src,
            dst_node_id=dst,
            model=model("traffic.cbr.v1", rate_pps=rate_pps),
            start_s=0.0,
            stop_s=self.duration_s,
            mcs=mcs,
        )
        return self

    def with_jammer(self, jammer_id: str, node_id: str) -> ScenarioBuilder:
        self.jammers[jammer_id] = JammerSpec(
            jammer_id=jammer_id,
            node_id=node_id,
            interface_id="rf0",
            waveform=model("jammer.barrage.v1"),
        )
        return self

    def with_propagation(self, model_type: str, **params: Any) -> ScenarioBuilder:
        self.propagation = model(model_type, **params)
        return self

    def with_preset(self, preset: ScenarioPreset) -> ScenarioBuilder:
        self.preset_refs.append(PresetRef(preset_id=preset.preset_id, version=preset.version))
        return self

    def with_binding(
        self, instance_id: str, plugin_id: str, *, params: Mapping[str, Any] | None = None
    ) -> ScenarioBuilder:
        self.bindings[instance_id] = PluginBinding(
            instance_id=instance_id,
            plugin_id=plugin_id,
            plugin_version=VERSION,
            params=dict(params or {}),
        )
        return self

    def with_control(
        self,
        instance_id: str,
        manifest: PluginManifest,
        *,
        scope: ControlScope | None = None,
        trigger: TriggerPolicy | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ScenarioBuilder:
        self.bindings[instance_id] = PluginBinding(
            instance_id=instance_id,
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            scope=scope if scope is not None else ControlScope(all_nodes=True),
            trigger=trigger
            if trigger is not None
            else TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0),
            params=dict(params or {}),
        )
        return self

    def with_data_binding(
        self, asset: CollectedDataAsset, nodes: Mapping[str, str], **alignment: Any
    ) -> ScenarioBuilder:
        """Bind ``asset`` to the Radio Interfaces named by ``nodes`` (``raw id -> node id``)."""
        self.data_bindings.append(
            DataBindingEntry(
                asset_id=asset.asset_id,
                asset_version=asset.version,
                binding_map=BindingMap(
                    raw_to_node_id=dict(nodes),
                    raw_to_interface_id={f"port-{i}": "rf0" for i in range(len(nodes))},
                ),
                alignment=DataAlignmentPolicy(**alignment),
            )
        )
        return self

    def with_pruning(self, **policy: Any) -> ScenarioBuilder:
        self.pruning = policy
        return self

    def build(self, *, base_seed: int = 42) -> ScenarioSpec:
        from wsim.contracts import InterferencePruningPolicy

        return ScenarioSpec(
            scenario_id=self.scenario_id,
            duration_s=self.duration_s,
            preset_refs=tuple(self.preset_refs),
            environment=EnvironmentSpec(propagation=self.propagation),
            node_profiles=self.profiles,
            nodes=self.nodes,
            logical_links=self.links,
            traffic_flows=self.flows,
            jammers=self.jammers,
            interference_pruning=InterferencePruningPolicy(**self.pruning),
            data_bindings=tuple(self.data_bindings),
            plugin_bindings=self.bindings,
            base_seed=base_seed,
        )


def two_node_link(
    scenario_id: str, *, duration_s: float, distance_m: float = 60.0, **interface_settings: Any
) -> ScenarioBuilder:
    """``a -> b`` with one CBR flow; ``a`` transmits in TDMA slot 0 and ``b`` in slot 5."""
    return (
        ScenarioBuilder(scenario_id, duration_s=duration_s)
        .with_profiles(
            terminal_profile(
                "node-a", stack_params={**SLOT, "tx_slots": [0]}, **interface_settings
            ),
            terminal_profile(
                "node-b", stack_params={**SLOT, "tx_slots": [5]}, **interface_settings
            ),
        )
        .with_node("a", "node-a", (0.0, 0.0, 1.5))
        .with_node("b", "node-b", (distance_m, 0.0, 1.5))
        .with_link("a", "b")
        .with_flow("victim", "a", "b")
    )


def plain_link(*, duration_s: float = 0.5) -> ScenarioSpec:
    """GC-1's smallest relative: one link under the physical model, nothing else in the air."""
    return two_node_link("plain-link", duration_s=duration_s).build()


def jammed_link_builder(*, duration_s: float = 0.6) -> ScenarioBuilder:
    """The victim link under a barrage jammer that shares exactly its band (GC-4)."""
    return (
        two_node_link("jammed-link", duration_s=duration_s)
        .with_profiles(jammer_profile())
        .with_node("j", "jammer", (60.0, 80.0, 10.0))
        .with_jammer("barrage", "j")
    )


def jammed_link(*, duration_s: float = 0.6) -> ScenarioSpec:
    return jammed_link_builder(duration_s=duration_s).build()


def co_channel_link(
    *,
    with_talker: bool = True,
    with_weak_talker: bool = False,
    with_jammer: bool = False,
) -> ScenarioSpec:
    """GC-2: the victim link beside co-channel sources it shares no Logical Link with.

    ``x -> y`` is a talker whose transmitter sits 100 m from the victim receiver ``b``; ``w -> z``
    is a weak one about a kilometre away, which only a lowered ``I/N`` pruning threshold keeps in
    the coupling graph; the jammer is a standalone source that belongs to no link at all.
    """
    slot = {"frame_duration_s": 0.05, "slots_per_frame": 10}
    builder = two_node_link("co-channel", duration_s=1.0).with_profiles(
        terminal_profile("talker", stack_params={**slot, "tx_slots": [0]}),
        terminal_profile("listener", stack_params={**slot, "tx_slots": [6]}),
    )

    def talker(prefix: str, position_x: float, flow_id: str) -> None:
        builder.with_node(prefix, "talker", (position_x, 0.0, 1.5))
        builder.with_node(f"{prefix}x", "listener", (position_x + 60.0, 0.0, 1.5))
        builder.with_link(prefix, f"{prefix}x")
        builder.with_flow(flow_id, prefix, f"{prefix}x", rate_pps=20.0)  # one packet a frame

    if with_talker:
        talker("x", 160.0, "talker")
    if with_weak_talker:
        talker("w", 1132.0, "weak")
    if with_jammer:
        builder.with_profiles(jammer_profile(width_hz=60e6))
        builder.with_node("j", "jammer", (60.0, 80.0, 10.0))
        builder.with_jammer("barrage", "j")
    return builder.build()


def mesh(**settings: Any) -> ScenarioSpec:
    """The generated heterogeneous network: 64 nodes of five roles and about ``2N`` links."""
    params: dict[str, Any] = {"duration_s": 0.5, **settings}
    return MeshScenarioGenerator().generate(
        params, SeededRng(int(params.get("base_seed", 42)), "scenario")
    )


def small_marl_mesh(*, duration_s: float = 0.45) -> ScenarioSpec:
    """A 28-node mesh whose alpha subnet is controlled by the per-target MARL power policy."""
    return mesh(
        scenario_id="marl-mesh",
        clusters=2,
        terminals_per_cluster=8,
        bravo_terminals=8,
        gateways=1,
        monitors=1,
        duration_s=duration_s,
        control="marl_power",
    )


def victims_scope() -> ControlScope:
    """The two Radio Interfaces of the victim link."""
    return ControlScope(
        interface_refs=(
            InterfaceTargetRef(node_id="a", interface_id="rf0"),
            InterfaceTargetRef(node_id="b", interface_id="rf0"),
        )
    )


def with_control(spec: ScenarioSpec, *bindings: PluginBinding) -> ScenarioSpec:
    return spec.model_copy(
        update={"plugin_bindings": {**spec.plugin_bindings, **{b.instance_id: b for b in bindings}}}
    )


# --------------------------------------------------------------------------
# Plugin catalogs and manifests
# --------------------------------------------------------------------------


def lenient_sensing() -> PluginManifest:
    """The official ``sensing`` policy manifest with the lenient request budget."""
    from plugins_examples import spectrum_sensing_manifest

    return spectrum_sensing_manifest().model_copy(update={"timeout_ms": LENIENT_MS})


def lenient_hop(*, delay_s: float = 0.0505) -> PluginManifest:
    """The official ``spectrum_control`` hop policy manifest, ``in_process``, lenient budget."""
    from plugins_examples import anti_jamming_hop_manifest

    return anti_jamming_hop_manifest(
        decision_delay_s=delay_s, isolation=ExecutionIsolation.IN_PROCESS
    ).model_copy(update={"timeout_ms": LENIENT_MS})


def lenient_plugins(materialized: Any = None, policy: PolicyFactory | None = None) -> PluginCatalog:
    """The official plugins with control budgets a loaded host cannot miss.

    The official manifests give a control request 500 ms. Under concurrency on a shared machine
    that is a budget a healthy policy can lose to thread scheduling alone — and a lost budget is a
    fallback action — so the concurrency cases raise it, as the control bridge tests do.
    ``materialized`` and ``policy`` swap in doubles for the patch antenna and the MARL policy.
    """
    from dataclasses import replace

    from plugins_examples import per_target_marl_power_manifest

    base = official_plugins().with_manifests(
        [
            per_target_marl_power_manifest().model_copy(update={"timeout_ms": LENIENT_MS}),
            lenient_sensing(),
            lenient_hop(),
        ]
    )
    if materialized is None and policy is None:
        return base
    return replace(
        base,
        materialized_plugins={
            **base.materialized_plugins,
            **({PATCH: materialized} if materialized else {}),
        },
        pool_policies={**base.pool_policies, **({MARL: policy} if policy else {})},
        control_plugins={**base.control_plugins, **({MARL: policy} if policy else {})},
    )


REPLAY = ("golden.measured_replay", VERSION)


def replay_manifest() -> PluginManifest:
    return PluginManifest(
        plugin_id=REPLAY[0],
        version=VERSION,
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="golden.support:MeasuredReplayPlugin",
        config_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["asset_id"],
            "properties": {
                "asset_id": {"type": "string", "minLength": 1},
                "ir_kind": {"enum": [kind.value for kind in MaterializedIrKind]},
            },
        },
        dependencies_lock_hash="lock-golden-measured-replay",
    )


class MeasuredReplayPlugin:
    """``Materialized Plugin`` replaying a registered asset as the ``Materialized IR``.

    The adapter wrote the asset in the canonical channel-trace or PER-table layout; what the
    engine reads is a ``Materialized IR`` of the matching kind. This plugin bridges the two: it
    reads the asset's bytes from the store (verifying nothing — the store already did when it
    handed the record out) and writes them as the canonical IR file of ``ir_kind``.
    """

    def __init__(self, store_root: Path) -> None:
        self._root = store_root

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        del rng  # measured data is replayed, never drawn
        kind = MaterializedIrKind(params.get("ir_kind", MaterializedIrKind.CHANNEL_TRACE_TENSOR))
        asset = upstream_assets[str(params["asset_id"])]
        source = pq.read_table(self._root / asset.uri)
        schema = ir_arrow_schema(kind)
        columns = {
            name: (
                source.column(name).cast(schema.field(name).type)
                if name in source.column_names
                else pa.nulls(source.num_rows, type=schema.field(name).type)
            )
            for name in schema.names
        }
        path = out_dir / "replayed.parquet"
        write_ir_parquet(kind, pa.table(columns, schema=schema), path)
        return kind, path, "1.0"


def golden_plugins(store: SqliteArtifactStore, **swaps: Any) -> PluginCatalog:
    """The lenient official plugins plus the measured-asset replay plugin bound to ``store``."""
    from dataclasses import replace

    base = lenient_plugins(**swaps)
    return replace(
        base,
        manifests={**base.manifests, REPLAY: replay_manifest()},
        materialized_plugins={
            **base.materialized_plugins,
            REPLAY: MeasuredReplayPlugin(store.root),
        },
    )


class CountingMaterializedPlugin:
    """The patch-antenna plugin, counting how often it is asked to compute its grid."""

    def __init__(self) -> None:
        self._inner = DirectionalPatchAntennaPlugin()
        self.calls = 0
        self._lock = threading.Lock()

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        with self._lock:
            self.calls += 1
        return self._inner.materialize(params, upstream_assets, rng, out_dir)


class HoldingPolicy:
    """The MARL power policy, holding each batch for a moment and counting those in flight.

    The hold makes concurrent runners overlap on the inference pool, so a pool that let more
    batches in flight than it has slots would be seen doing so. ``hold_s`` is wall-clock time
    inside a test double, never inside a simulation.
    """

    def __init__(self, *, hold_s: float = 0.02, ledger: dict[str, int] | None = None) -> None:
        self._inner = PerTargetMarlPowerPolicy()
        self._hold_s = hold_s
        self._ledger = ledger if ledger is not None else {"active": 0, "peak": 0, "batches": 0}
        self._lock = threading.Lock()

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        with self._lock:
            self._ledger["active"] += 1
            self._ledger["peak"] = max(self._ledger["peak"], self._ledger["active"])
            self._ledger["batches"] += 1
        try:
            time.sleep(self._hold_s)
            return self._inner.on_tick_batch(
                sim_time_s, target_views, target_states, blackboard_in, target_rngs, params
            )
        finally:
            with self._lock:
                self._ledger["active"] -= 1

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return self._inner.fallback_batch(sim_time_s, target_ids, reason)


def holding_policy(hold_s: float = 0.02, ledger: dict[str, int] | None = None) -> PolicyFactory:
    def build() -> PerTargetMarlPowerPolicy:
        return HoldingPolicy(hold_s=hold_s, ledger=ledger)  # type: ignore[return-value]

    return build


# --------------------------------------------------------------------------
# Measured data, through the real adapters
# --------------------------------------------------------------------------

#: The measurement columns of a raw link-trace export, in the order the rows write them.
TRACE_MEASUREMENTS = (
    "path_loss_db",
    "sinr_db",
    "ref_signal_power_dbm",
    "noise_plus_interference_dbm",
)
#: Header of a raw link-trace export, as a field tool writes it.
TRACE_COLUMNS = "timestamp,src_node_id,dst_node_id,src_interface_id,dst_interface_id," + ",".join(
    TRACE_MEASUREMENTS
)
#: Raw ids of the victim link's ends and Radio Interfaces, as a field tool names them.
RAW_LINK = {"node-a": "a", "node-b": "b"}
#: The ``Binding Map`` of every trace asset: raw ids onto the ``a -> b`` link.
LINK_BINDING = BindingMap(
    raw_to_node_id=RAW_LINK,
    raw_to_interface_id={"port-0": "rf0", "port-1": "rf0"},
)


def trace_row(
    sim_time_s: float, *, path_loss_db: float | None = None, **measured: float | None
) -> str:
    """One raw sample: a measurement that was not made is an empty cell, as a logger leaves it."""
    values: dict[str, float | None] = {
        "path_loss_db": path_loss_db,
        "sinr_db": None,
        "ref_signal_power_dbm": None,
        "noise_plus_interference_dbm": None,
        **measured,
    }
    cells = ["" if values[name] is None else f"{values[name]:g}" for name in TRACE_MEASUREMENTS]
    return f"{sim_time_s:g},node-a,node-b,port-0,port-1," + ",".join(cells) + "\n"


def ingest_trace(
    store: SqliteArtifactStore,
    directory: Path,
    asset_id: str,
    rows: list[str],
    *,
    gap_policy: GapPolicy = GapPolicy.FAIL_FAST,
) -> CollectedDataAsset:
    """Ingest a raw link-trace export through ``LinkLossOrSnrAdapter`` and register it."""
    raw = directory / f"{asset_id}.csv"
    raw.write_text(TRACE_COLUMNS + "\n" + "".join(rows), encoding="utf-8")
    return ingest_asset(
        LinkLossOrSnrAdapter(),
        str(raw),
        asset_id,
        VERSION,
        LINK_BINDING,
        DataAlignmentPolicy(gap_policy=gap_policy),
        store,
    )


def every(cadence_s: float, until_s: float) -> list[float]:
    return [round(index * cadence_s, 6) for index in range(int(round(until_s / cadence_s)) + 1)]


def loss_trace_rows(loss_db: float = 90.0) -> list[str]:
    """A constant measured path loss, sampled every 0.2 s across the simulated second."""
    return [trace_row(t, path_loss_db=loss_db) for t in every(0.2, 1.0)]


def sinr_trace_rows(sinr_db: float = 15.0, *, with_signal_power: bool = False) -> list[str]:
    """A constant measured SINR; with ``with_signal_power`` also ``S(t)`` and the ``N+I`` floor."""
    signal_dbm, floor_dbm = -70.0, -70.0 - sinr_db
    extra: dict[str, float] = (
        {"ref_signal_power_dbm": signal_dbm, "noise_plus_interference_dbm": floor_dbm}
        if with_signal_power
        else {}
    )
    return [trace_row(t, sinr_db=sinr_db, **extra) for t in every(0.2, 1.0)]


def gapped_trace_rows() -> list[str]:
    """A loss trace sampled every 0.1 s whose sample at 0.3 s is missing."""
    return [trace_row(t, path_loss_db=90.0) for t in every(0.1, 0.6) if not math.isclose(t, 0.3)]


def ingest_per_table(
    store: SqliteArtifactStore,
    directory: Path,
    asset_id: str,
    points: list[tuple[int, float, float]],
) -> CollectedDataAsset:
    """Ingest a raw PER calibration table (``mcs, snr_db, per`` rows) through its adapter."""
    raw = directory / f"{asset_id}.csv"
    raw.write_text(
        "mcs,snr_db,per\n" + "".join(f"{mcs},{snr},{per}\n" for mcs, snr, per in points),
        encoding="utf-8",
    )
    return ingest_asset(
        PerBlerTableAdapter(),
        str(raw),
        asset_id,
        VERSION,
        BindingMap(),
        DataAlignmentPolicy(),
        store,
    )


def replayed_ir_id(
    store: SqliteArtifactStore,
    executor: RunExecutor,
    asset: CollectedDataAsset,
    ir_kind: MaterializedIrKind,
) -> str:
    """``ir_id`` of ``asset`` replayed as ``ir_kind`` — materialized once, then served by the cache.

    A scenario names a ``PER_LOOKUP_TABLE`` through ``per_table_ref``, so the id has to be known
    before the scenario is compiled; the compilation that follows finds the artifact cached.
    """
    runner = MaterializationRunner(store)
    executor.register_plugins(store)
    plugin = executor.plugins.materialized_plugins[REPLAY]
    artifact = runner.resolve_or_materialize(
        plugin,
        executor.plugins.manifests[REPLAY],
        {"asset_id": asset.asset_id, "ir_kind": ir_kind.value},
        {asset.asset_id: asset},
        42,
    )
    return artifact.ir_id


def measured_link(
    asset: CollectedDataAsset,
    mode: ChannelAuthorityMode,
    *,
    duration_s: float = 0.5,
    with_jammer: bool = False,
    per_table: CollectedDataAsset | None = None,
    per_table_ref: str | None = None,
    **alignment: Any,
) -> ScenarioSpec:
    """The victim link replaying ``asset`` under ``mode``, through the replay plugin.

    ``per_table`` is an ingested ``PER_BLER_TABLE`` asset the link reads through ``per_table_ref``
    (see :func:`replayed_ir_id``); the binding's alignment ``policy`` carries the out-of-range
    policy its lookups follow.
    """
    builder = two_node_link(
        "measured-link",
        duration_s=duration_s,
        channel_mode=mode,
        per_table_ref=per_table_ref,
    )
    if mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE:
        builder.with_propagation("prop.passthrough.v1", interference_coupling_exponent=3.0)
    builder.with_binding(
        "replay-trace",
        REPLAY[0],
        params={
            "asset_id": asset.asset_id,
            "ir_kind": MaterializedIrKind.CHANNEL_TRACE_TENSOR.value,
        },
    )
    builder.with_data_binding(asset, RAW_LINK, **alignment)
    if per_table is not None:
        builder.with_binding(
            "replay-per",
            REPLAY[0],
            params={
                "asset_id": per_table.asset_id,
                "ir_kind": MaterializedIrKind.PER_LOOKUP_TABLE.value,
            },
        )
        builder.with_data_binding(per_table, RAW_LINK, **alignment)
    if with_jammer:
        builder.with_profiles(jammer_profile())
        builder.with_node("j", "jammer", (60.0, 80.0, 10.0))
        builder.with_jammer("barrage", "j")
    return builder.build()


# --------------------------------------------------------------------------
# Reading what a run archived
# --------------------------------------------------------------------------


def packet_records(
    store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[PacketEventRecord, ...]:
    """The packet trace of ``manifest``, read back after its checksum was verified."""
    digest = manifest.artifact_checksums["packet_trace"]
    path = store.verify_file_sha256(packet_trace_uri(digest), digest)
    return read_packet_trace_parquet(path)


def events_of(store: SqliteArtifactStore, manifest: RunManifest, kind: str) -> list[Any]:
    """The engine events of one ``kind`` that ``manifest`` archived, in virtual-time order."""
    digest = manifest.artifact_checksums["event_trace"]
    path = store.verify_file_sha256(trace_uri("event_trace", digest), digest)
    return [event for event in read_event_trace_parquet(path) if event.event_kind == kind]


def control_log(
    store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[ControlReplayEntry, ...]:
    """The ``Control Blackboard`` decisions of a controlled run, as its replay log archived them."""
    uri = manifest.control_replay_log_uri
    assert uri is not None, f"run {manifest.run_id} archived no control replay log"
    path = store.verify_file_sha256(uri, manifest.artifact_checksums["control_replay_log"])
    return read_control_replay_parquet(path)


def value_of(record: PacketEventRecord, name: str) -> float:
    """A measured field of a packet record; the record must have been adjudicated."""
    value = getattr(record, name)
    assert value is not None, f"record {record.lineage.transmission_id} has no {name}"
    measured = float(value)
    return measured


def path_loss_db(distance_m: float, frequency_hz: float = 2.4e9, *, exponent: float = 3.0) -> float:
    """``PL(d0) + 10·n·log10(d/d0)`` with ``d0 = 1 m``: the scenarios' propagation model."""
    free_space_1m = 20.0 * math.log10(4.0 * math.pi * frequency_hz / 299_792_458.0)
    return free_space_1m + 10.0 * exponent * math.log10(distance_m)


def noise_dbm(bandwidth_hz: float = 20e6) -> float:
    """Thermal noise over ``bandwidth_hz`` for a 5 dB receiver noise figure."""
    return -174.0 + 10.0 * math.log10(bandwidth_hz) + 5.0


def linear(db: float) -> float:
    return math.pow(10.0, db / 10.0)


def db(linear_power: float) -> float:
    return 10.0 * math.log10(linear_power)


def sinr_with_interference(signal_dbm: float, *interference_dbm: float) -> float:
    """``S / (N + ΣI)`` for the victim receiver, in dB."""
    return db(linear(signal_dbm) / (linear(noise_dbm()) + sum(linear(i) for i in interference_dbm)))


def interface_target(node_id: str, interface_id: str = "rf0") -> str:
    return f"iface:{node_id}:{interface_id}"


def coupling_pairs(store: SqliteArtifactStore, spec: ScenarioSpec) -> set[tuple[str, str]]:
    """``(transmitter, receiver)`` pairs of the ``Interference Coupling`` graph built for ``spec``.

    The scenario is compiled into ``store`` and prepared on a reference engine, exactly as a run
    would prepare it; the graph is read before any virtual time passes.
    """
    plan = RunExecutor(plugins=golden_plugins(store)).compile(spec, store)
    adapter = ReferenceDiscreteEventAdapter()
    try:
        adapter.prepare(plan, {}, spec.base_seed)
        return {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()}
    finally:
        adapter.close()


# --------------------------------------------------------------------------
# Engine probe
# --------------------------------------------------------------------------


class EngineProbe:
    """An engine factory that counts runs, and can make them fail or wait until released.

    Every run still gets its own real reference engine: the probe only observes and, when a test
    asks, intervenes at ``step_until``.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started = 0
        self.running = 0
        self.peak_running = 0
        self.fail = False
        self.gate: threading.Event | None = None

    def __call__(self) -> ReferenceDiscreteEventAdapter:
        probe = self

        class _Probed(ReferenceDiscreteEventAdapter):
            def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
                with probe._lock:
                    probe.started += 1
                    probe.running += 1
                    probe.peak_running = max(probe.peak_running, probe.running)
                super().prepare(build_plan, ir_paths, seed)

            def step_until(self, target_time_s: float) -> None:
                if probe.gate is not None:
                    probe.gate.wait()
                if probe.fail:
                    raise RuntimeError("engine probe was asked to fail")
                super().step_until(target_time_s)

            def close(self) -> None:
                super().close()
                with probe._lock:
                    probe.running -= 1

        return _Probed()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "started": self.started,
                "running": self.running,
                "peak_running": self.peak_running,
            }


def release_when(probe: EngineProbe, running: int) -> threading.Event:
    """Hold every run at its first engine step until ``running`` of them are in flight.

    Returns an event that is set once they are. Runs start together that way, whatever else the
    machine is doing, so a test can state how many were in flight without racing the clock.
    """
    gate = threading.Event()
    probe.gate = gate
    released = threading.Event()

    def watch() -> None:
        while probe.snapshot()["running"] < running:
            time.sleep(0.001)
        gate.set()
        released.set()

    threading.Thread(target=watch, daemon=True).start()
    return released


def wait_until(condition: Callable[[], bool], *, timeout_s: float = 120.0) -> None:
    """Wait for a state the background workers reach; fail if they do not reach it in time."""
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("the gateway did not reach the expected state in time")
        time.sleep(0.005)


# --------------------------------------------------------------------------
# Test accounts
# --------------------------------------------------------------------------

#: The password every test account is created with; the stored hash is computed once, so fixture
#: setup pays no scrypt cost.
TEST_PASSWORD = "console-test-passphrase"
TEST_PASSWORD_HASH = hash_password(TEST_PASSWORD)


def make_user(
    store: SqliteArtifactStore, *, username: str = "researcher", admin: bool = False
) -> UserRecord:
    """One platform account on ``store``, holding the shared test password."""
    return store.create_user(username, TEST_PASSWORD_HASH, is_admin=admin)


def make_access_token(store: SqliteArtifactStore, user: UserRecord, *, name: str = "tests") -> str:
    """One access token of ``user``; its text is returned once, as the console returns it."""
    _, value = identity.create_access_token(store, user, user.user_id, name)
    return value


# --------------------------------------------------------------------------
# Gateway harnesses
# --------------------------------------------------------------------------


def make_service(
    store: SqliteArtifactStore,
    *,
    executor: RunExecutor | None = None,
    gpu_worker_slots: int = 2,
    max_job_workers: int = 2,
) -> GatewayService:
    """A gateway service on ``store`` that presents itself as the x64 + RTX 5090 compute host."""
    return GatewayService(
        store,
        executor=executor,
        host_arch=COMPUTE_HOST["host_arch"],
        gpu_model=COMPUTE_HOST["gpu_model"],
        gpu_worker_slots=gpu_worker_slots,
        max_job_workers=max_job_workers,
    )


class LiveGateway:
    """A real uvicorn server running the gateway in a thread of this process, on a free port, over
    HTTPS with a self-signed certificate of its own.

    ``cert_path`` is the certificate the server presents; passed to a client as
    ``verify=cert_path`` (or as ``WSIM_GATEWAY_CA_FILE``) it is the deployment's trust anchor.
    """

    cert_path: Path
    """The certificate the gateway serves with; set once the server has started."""

    key_path: Path
    """The matching private key; set once the server has started."""

    def __init__(self, service: GatewayService, *, tls_dir: Path | None = None) -> None:
        self._service = service
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._tls_dir = tls_dir
        self._scratch: tempfile.TemporaryDirectory[str] | None = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    def __enter__(self) -> LiveGateway:
        directory = self._tls_dir
        if directory is None:
            self._scratch = tempfile.TemporaryDirectory(
                prefix="wsim-live-gateway-tls-", ignore_cleanup_errors=True
            )
            directory = Path(self._scratch.name)
        self.cert_path, self.key_path = ensure_certificate(directory, names=())
        reservation = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        reservation.bind(("127.0.0.1", 0))
        self.port = reservation.getsockname()[1]
        config = uvicorn.Config(
            create_gateway_app(service=self._service),
            log_level="warning",
            access_log=False,
            ssl_certfile=str(self.cert_path),
            ssl_keyfile=str(self.key_path),
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [reservation]}, daemon=True
        )
        self._thread.start()
        deadline = time.monotonic() + 120.0
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the live gateway did not start")
            time.sleep(0.01)
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=60.0)
        if self._scratch is not None:
            self._scratch.cleanup()
            self._scratch = None


@contextmanager
def live_gateway(service: GatewayService) -> Iterator[LiveGateway]:
    with LiveGateway(service) as gateway:
        yield gateway


def write_yaml(directory: Path, name: str, document: Any) -> Path:
    """Write ``document`` as the YAML file an author would have written."""
    path = directory / name
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def console_script() -> str:
    """The installed ``wsim`` entry point of this environment."""
    script = Path(sys.executable).with_name("wsim")
    assert script.is_file(), f"the wsim console script is not installed next to {sys.executable}"
    return str(script)


def upgraded_manifest(api: str) -> EngineCapabilityManifest:
    """The reference ``Engine Capability Manifest`` after a non-breaking minor upgrade.

    The upgrade adds a primitive and a Control Knob that no existing plugin has heard of; plugins
    bound to ``>=1.0.0,<2.0.0`` must compile against it unchanged.
    """
    from wsim.contracts import (
        ApplyBoundary,
        ControlKnobSpec,
        DirtyGraphKind,
        KnobTargetLevel,
        PrimitiveCategory,
        PrimitiveSchema,
    )

    base = reference_capability_manifest()
    return base.model_copy(
        update={
            "engine_capability_api": api,
            "primitives": (
                *base.primitives,
                PrimitiveSchema(
                    primitive_id="ant.hybrid_beam.v1",
                    category=PrimitiveCategory.ANTENNA,
                    version=PRIMITIVE_VERSION,
                    params_json_schema={"type": "object"},
                ),
            ),
            "knobs": (
                *base.knobs,
                ControlKnobSpec(
                    knob_id="radio.beam_index",
                    target_level=KnobTargetLevel.INTERFACE,
                    apply_boundary=ApplyBoundary.NEXT_FRAME_BOUNDARY,
                    dirty_graphs=(DirtyGraphKind.INTERFERENCE_GRAPH,),
                ),
            ),
        }
    )


class UpgradedEngine(ReferenceDiscreteEventAdapter):
    """The reference engine publishing an upgraded ``Engine Capability Manifest``."""

    def __init__(self, api: str) -> None:
        super().__init__()
        self._upgraded = upgraded_manifest(api)

    def capability_manifest(self) -> EngineCapabilityManifest:
        return self._upgraded
