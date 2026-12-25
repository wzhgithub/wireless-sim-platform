"""Builders and readers for the enhanced reference engine tests (seams S1 and S2).

Everything is plain deterministic data: no clock and no global generator. Scenarios are compiled
through the real ``wsim.compiler.compile_scenario`` (Seam S1) against the reference manifest and
executed on ``ReferenceDiscreteEventAdapter`` (Seam S2), directly or through
``wsim.runtime.run_simulation``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    compile_plan,
    interface,
    interface_target,
    knob_commit,
    node_target,
    profile,
    read_events,
    read_trace,
    run,
    store_plan,
)

from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ChannelAuthorityMode,
    ControlScope,
    LinkRole,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PacketEventRecord,
    PluginBinding,
    PluginManifest,
    ScenarioSpec,
    SimViewSnapshot,
    TriggerKind,
    TriggerPolicy,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.store import SqliteArtifactStore
from wsim.store.rng import SeededRng

PRIMITIVE_VERSION = "1.0.0"
#: ``(center_hz, bandwidth_hz)`` of the band every scenario of these tests uses.
ACCESS_BAND = (2.4e9, 20e6)
#: A short TDMA frame with one TX slot per Radio Interface: collision-free access.
SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}
#: A packet short enough to fit one 1 ms slot at MCS 0 under the built-in PHY.
SHORT_PACKET_BYTES = 64


def model(model_type: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=model_type, version=PRIMITIVE_VERSION, params=params)


def seeded_rng(key: str = "test", *, seed: int = 42) -> SeededRng:
    """A deterministic stream, as a plugin or a materializer receives one."""
    return SeededRng(seed, key)


def access_profile(
    profile_id: str,
    role: NodeRole = NodeRole.TERMINAL,
    *,
    tx_power_dbm: float = 30.0,
    stack: str = "mac.tdma.v1",
    stack_params: Mapping[str, Any] | None = None,
    mobility: str = "mob.static.v1",
    mobility_params: Mapping[str, Any] | None = None,
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
) -> NodeProfile:
    """One Radio Interface ``rf0`` on the access band, with the short TDMA frame by default."""
    return profile(
        profile_id,
        role,
        interface(
            "rf0",
            ACCESS_BAND,
            tx_power_dbm=tx_power_dbm,
            stack=stack,
            stack_params=dict(SLOT if stack_params is None else stack_params),
            channel_mode=channel_mode,
        ),
        mobility=mobility,
        mobility_params=mobility_params,
    )


def prepared(
    spec: ScenarioSpec,
    *,
    seed: int | None = None,
    plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
    **adapter_options: Any,
) -> ReferenceDiscreteEventAdapter:
    """Compile ``spec`` (Seam S1) and hand the plan to a prepared reference engine (Seam S2).

    ``plugins`` is the registry of the ``Control Policy Plugin`` and ``Materialized Plugin``
    manifests the scenario binds.
    """
    plan = compile_scenario(spec, reference_capability_manifest(), plugins=dict(plugins or {}))
    adapter = ReferenceDiscreteEventAdapter(**adapter_options)
    adapter.prepare(plan, {}, plan.expanded_scenario.base_seed if seed is None else seed)
    return adapter


def drive(adapter: ReferenceDiscreteEventAdapter, *until_s: float) -> None:
    """Advance the engine through each instant of ``until_s`` in turn."""
    for instant in until_s:
        adapter.step_until(instant)


def view_of(adapter: ReferenceDiscreteEventAdapter, node_id: str) -> SimViewSnapshot:
    """The engine's view of one node at the virtual time it has settled."""
    return adapter.snapshot_views([node_target(node_id)])[node_target(node_id)]


def events_of(events: Sequence[Any], kind: str) -> list[Any]:
    """The engine events of one kind, in virtual-time order."""
    return [event for event in events if event.event_kind == kind]


def hop_records(records: Sequence[PacketEventRecord], **fields: Any) -> list[PacketEventRecord]:
    """The hop records whose named fields equal the given values."""
    return [
        record
        for record in records
        if all(getattr(record, name) == value for name, value in fields.items())
    ]


def registry(manifest: PluginManifest) -> dict[tuple[str, str], PluginManifest]:
    """A plugin registry holding one manifest, as ``compile_scenario`` takes it."""
    return {(manifest.plugin_id, manifest.version): manifest}


def handover_a3_binding(
    *,
    instance_id: str = "handover",
    scope: ControlScope | None = None,
    interval_ms: float = 200.0,
    params: Mapping[str, Any] | None = None,
) -> PluginBinding:
    """A binding of the A3 handover policy over ``scope``, polled every ``interval_ms``."""
    manifest = handover_a3_manifest()
    return PluginBinding(
        instance_id=instance_id,
        plugin_id=manifest.plugin_id,
        plugin_version=manifest.version,
        scope=scope if scope is not None else ControlScope(all_nodes=True),
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=interval_ms),
        params=dict(params or {}),
    )


def two_cell_scenario(
    *,
    duration_s: float = 4.0,
    speed_mps: float = 40.0,
    start_x_m: float = 40.0,
    end_x_m: float = 160.0,
    policy: bool = True,
    interval_ms: float = 200.0,
    policy_params: Mapping[str, Any] | None = None,
    traffic: bool = True,
    station_power_dbm: float = 30.0,
    terminal_tx_power_dbm: float = 20.0,
    closed_loop: bool = False,
    rate_pps: float = 200.0,
    propagation: str = "prop.log_distance.v1",
    **propagation_params: Any,
) -> ScenarioSpec:
    """Two base stations and a terminal that drives from the cell of one into the cell of the
    other, sending packets to the core gateway ``g0``.

    ``bs1`` stands at ``x = 0`` and ``bs2`` at ``x = 200``; the terminal starts at ``start_x_m``
    and moves at ``speed_mps`` towards ``end_x_m`` (``closed_loop``: and shuttles back and forth).
    It is linked to both stations and both
    stations to ``g0``, so a packet of its flow reaches ``g0`` over two hops: the station it is
    handed to, then ``g0``. With ``policy`` the A3 handover policy decides which station that is.
    """
    builder = ScenarioBuilder("two-cell", duration_s=duration_s)
    if not propagation_params and propagation == "prop.log_distance.v1":
        propagation_params = {"exponent": 3.0}
    builder.with_propagation(propagation, **propagation_params)
    builder.with_profiles(
        access_profile("cell-station", NodeRole.RELAY, tx_power_dbm=station_power_dbm),
        access_profile("core", NodeRole.GATEWAY, tx_power_dbm=station_power_dbm),
        access_profile(
            "moving-terminal",
            NodeRole.TERMINAL,
            tx_power_dbm=terminal_tx_power_dbm,
            mobility="mob.waypoints.v1",
            mobility_params={
                "waypoints_m": [[0.0, 0.0, 0.0], [end_x_m - start_x_m, 0.0, 0.0]],
                "speed_mps": speed_mps,
                "closed_loop": closed_loop,
            },
        ),
    )
    builder.with_node("bs1", "cell-station", position=(0.0, 0.0, 20.0))
    builder.with_node("bs2", "cell-station", position=(200.0, 0.0, 20.0))
    builder.with_node("g0", "core", position=(100.0, 200.0, 20.0))
    builder.with_node("ue", "moving-terminal", position=(start_x_m, 0.0, 1.5))
    builder.with_link("ue", "rf0", "bs1", "rf0", link_id="ue-bs1-up")
    builder.with_link("ue", "rf0", "bs2", "rf0", link_id="ue-bs2-up")
    builder.with_link("bs1", "rf0", "g0", "rf0", link_id="bs1-g0", role=LinkRole.RELAY)
    builder.with_link("bs2", "rf0", "g0", "rf0", link_id="bs2-g0", role=LinkRole.RELAY)
    if traffic:
        builder.with_flow(
            "uplink", "ue", "g0", rate_pps=rate_pps, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0
        )
    if policy:
        binding = handover_a3_binding(interval_ms=interval_ms, params=policy_params)
        builder.plugin_bindings[binding.instance_id] = binding
    return builder.build()


__all__ = [
    "ACCESS_BAND",
    "HandoverA3Policy",
    "PRIMITIVE_VERSION",
    "SHORT_PACKET_BYTES",
    "SLOT",
    "ScenarioBuilder",
    "SqliteArtifactStore",
    "access_profile",
    "compile_plan",
    "compile_scenario",
    "drive",
    "events_of",
    "handover_a3_binding",
    "handover_a3_manifest",
    "hop_records",
    "interface_target",
    "knob_commit",
    "model",
    "node_target",
    "prepared",
    "read_events",
    "read_trace",
    "registry",
    "run",
    "seeded_rng",
    "store_plan",
    "two_cell_scenario",
    "view_of",
]
