"""Builders, plugin doubles and harnesses for the scheduler / gateway / CLI boundary tests.

Everything here drives the platform through its public seams — ``run_experiment`` (S4), the
gateway's ``/api/v1/*`` routes and ``GatewayClient`` (S5), and the ``wsim`` CLI — against a real
``SqliteArtifactStore``, the reference engine and the official reference plugins. The doubles say
what they do in their names: they count, hold or fail on purpose, and nothing else.
"""

from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import uvicorn
import yaml

from plugins_examples import PATCH_ANTENNA, per_target_marl_power_manifest
from plugins_examples.control_policies import PerTargetMarlPowerPolicy
from plugins_examples.patch_antenna import DirectionalPatchAntennaPlugin
from plugins_examples.scenario_generator import MeshScenarioGenerator
from wsim.contracts import (
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ControlAction,
    ControlScope,
    DataAssetKind,
    DataBindingEntry,
    DeterministicRng,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    LogicalLinkSpec,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    PluginManifest,
    PresetRef,
    RadioInterfaceSpec,
    ScenarioPreset,
    ScenarioSpec,
    SimViewSnapshot,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.protocols import MaterializedPlugin, ReadOnlyBlackboard
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.gateway import GatewayService, create_gateway_app, ensure_certificate, identity
from wsim.gateway.passwords import hash_password
from wsim.gpu_pool import PolicyFactory
from wsim.scheduler import PluginCatalog, RunExecutor, official_plugins
from wsim.store import SeededRng, SqliteArtifactStore
from wsim.store.identity import UserRecord

PRIMITIVE_VERSION = "1.0.0"
#: ``(center_hz, bandwidth_hz)``: the band the link, the victims and the jammer share.
ACCESS_BAND = (2.4e9, 20e6)
#: A victim band clear of a jammer on ``[2.39, 2.41] GHz``.
HOP_BAND = (2.43e9, 20e6)
SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
VERSION = "1.0.0"
PATCH = (PATCH_ANTENNA, VERSION)
MARL = ("plugins_examples.per_target_marl_power", VERSION)
#: ``plugin_id@version`` of the official comparison analyzer, as reports are keyed.
ANALYZER = "plugins_examples.comparison_analyzer@1.0.0"
#: A control request budget a loaded host cannot lose to thread scheduling alone.
LENIENT_MS = 5000


# --------------------------------------------------------------------------
# Scenarios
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
    *, band: tuple[float, float] = ACCESS_BAND, tx_power_dbm: float = 30.0
) -> NodeProfile:
    return profile(
        "jammer",
        NodeRole.JAMMER,
        interface("rf0", band, tx_power_dbm=tx_power_dbm, stack="mac.tx_only.v1"),
    )


class ScenarioBuilder:
    """Fluent builder of a scenario whose primitives come from the reference manifest."""

    def __init__(self, scenario_id: str, *, duration_s: float = 1.0) -> None:
        self.scenario_id = scenario_id
        self.duration_s = duration_s
        self.propagation = model("prop.log_distance.v1", exponent=3.0)
        self.profiles: dict[str, NodeProfile] = {}
        self.nodes: dict[str, HeterogeneousNodeSpec] = {}
        self.links: dict[str, LogicalLinkSpec] = {}
        self.flows: dict[str, TrafficFlowSpec] = {}
        self.jammers: dict[str, Any] = {}
        self.preset_refs: list[PresetRef] = []
        self.data_bindings: list[DataBindingEntry] = []
        self.bindings: dict[str, PluginBinding] = {}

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

    def with_link(self, src: str, dst: str) -> ScenarioBuilder:
        self.links[f"{src}>{dst}"] = LogicalLinkSpec(
            link_id=f"{src}>{dst}",
            src_node_id=src,
            src_interface_id="rf0",
            dst_node_id=dst,
            dst_interface_id="rf0",
        )
        return self

    def with_flow(
        self, flow_id: str, src: str, dst: str, *, rate_pps: float = 10.0
    ) -> ScenarioBuilder:
        self.flows[flow_id] = TrafficFlowSpec(
            flow_id=flow_id,
            src_node_id=src,
            dst_node_id=dst,
            model=model("traffic.cbr.v1", rate_pps=rate_pps),
            start_s=0.0,
            stop_s=self.duration_s,
        )
        return self

    def with_jammer(self, jammer_id: str, node_id: str) -> ScenarioBuilder:
        from wsim.contracts import JammerSpec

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

    def with_data_binding(self, asset: CollectedDataAsset, *nodes: str) -> ScenarioBuilder:
        """Bind ``asset`` to the Radio Interfaces of ``nodes`` through a ``Binding Map``."""
        self.data_bindings.append(
            DataBindingEntry(
                asset_id=asset.asset_id,
                asset_version=asset.version,
                binding_map=BindingMap(
                    raw_to_node_id={f"raw-node-{i}": node for i, node in enumerate(nodes)}
                ),
            )
        )
        return self

    def with_preset(self, preset: ScenarioPreset) -> ScenarioBuilder:
        """Reference a registered ``Scenario Preset`` bundle from the scenario."""
        self.preset_refs.append(PresetRef(preset_id=preset.preset_id, version=preset.version))
        return self

    def with_binding(
        self,
        instance_id: str,
        plugin_id: str,
        *,
        params: Mapping[str, Any] | None = None,
        scope: ControlScope | None = None,
        trigger: TriggerPolicy | None = None,
        version: str = VERSION,
    ) -> ScenarioBuilder:
        self.bindings[instance_id] = PluginBinding(
            instance_id=instance_id,
            plugin_id=plugin_id,
            plugin_version=version,
            scope=scope if scope is not None else ControlScope(all_nodes=True),
            trigger=trigger,
            params=dict(params or {}),
        )
        return self

    def build(self, *, base_seed: int = 42) -> ScenarioSpec:
        from wsim.contracts import EnvironmentSpec

        return ScenarioSpec(
            scenario_id=self.scenario_id,
            duration_s=self.duration_s,
            preset_refs=tuple(self.preset_refs),
            data_bindings=tuple(self.data_bindings),
            environment=EnvironmentSpec(propagation=self.propagation),
            node_profiles=self.profiles,
            nodes=self.nodes,
            logical_links=self.links,
            traffic_flows=self.flows,
            jammers=self.jammers,
            plugin_bindings=self.bindings,
            base_seed=base_seed,
        )


def plain_link(scenario_id: str = "plain-link", *, duration_s: float = 0.5) -> ScenarioSpec:
    """``a -> b`` at 60 m under the physical model, with one CBR flow."""
    return (
        ScenarioBuilder(scenario_id, duration_s=duration_s)
        .with_profiles(
            terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
            terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
        )
        .with_node("a", "node-a", (0.0, 0.0, 1.5))
        .with_node("b", "node-b", (60.0, 0.0, 1.5))
        .with_link("a", "b")
        .with_flow("f", "a", "b")
        .build()
    )


def patch_link(*, duration_s: float = 0.3) -> ScenarioSpec:
    """``a -> b`` on directional antennas whose gain grid the patch-antenna plugin materializes."""
    builder = ScenarioBuilder("patch-link", duration_s=duration_s).with_profiles(
        terminal_profile(
            "node-a",
            antenna="ant.directional.v1",
            antenna_params={"pointing_az_deg": 0.0},
            stack_params={**SLOT, "tx_slots": [0]},
        ),
        terminal_profile(
            "node-b",
            antenna="ant.directional.v1",
            antenna_params={"pointing_az_deg": 180.0},
            stack_params={**SLOT, "tx_slots": [5]},
        ),
    )
    builder.with_node("a", "node-a", (0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", (60.0, 0.0, 1.5))
    builder.with_link("a", "b")
    builder.with_flow("f", "a", "b")
    builder.with_binding("patch-antenna", PATCH_ANTENNA)
    return builder.build()


def jammed_link(*, duration_s: float = 0.6) -> ScenarioSpec:
    """``a -> b`` on the access band under a barrage jammer that shares exactly that band."""
    return (
        ScenarioBuilder("jammed-link", duration_s=duration_s)
        .with_profiles(
            terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
            terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
            jammer_profile(),
        )
        .with_node("a", "node-a", (0.0, 0.0, 1.5))
        .with_node("b", "node-b", (60.0, 0.0, 1.5))
        .with_node("j", "jammer", (60.0, 80.0, 10.0))
        .with_link("a", "b")
        .with_flow("f", "a", "b")
        .with_jammer("barrage", "j")
        .build()
    )


def victims_scope() -> ControlScope:
    """The two Radio Interfaces of the jammed link."""
    return ControlScope(
        interface_refs=(
            InterfaceTargetRef(node_id="a", interface_id="rf0"),
            InterfaceTargetRef(node_id="b", interface_id="rf0"),
        )
    )


def mesh(**settings: Any) -> ScenarioSpec:
    """The generated heterogeneous mesh (64 nodes by default) under its deterministic layout."""
    params = {"duration_s": 0.5, **settings}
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


def register_link_asset(
    store: SqliteArtifactStore,
    asset_id: str,
    *,
    has_reference_signal_power_s: bool = False,
    has_noise_plus_interference: bool = False,
    has_full_psd: bool = False,
) -> CollectedDataAsset:
    """Register a ``LINK_LOSS_OR_SNR`` asset record carrying the given capability flags.

    The bytes stand for a trace the compiler never reads: compilation looks at the record's flags.
    """
    uri, digest = store.put_bytes("assets", f"link trace {asset_id}".encode(), ".parquet")
    asset = CollectedDataAsset(
        asset_id=asset_id,
        version=VERSION,
        kind=DataAssetKind.LINK_LOSS_OR_SNR,
        uri=uri,
        sha256=digest,
        has_reference_signal_power_s=has_reference_signal_power_s,
        has_noise_plus_interference=has_noise_plus_interference,
        has_full_psd=has_full_psd,
    )
    store.register_asset(asset)
    return asset


def measured_link(
    mode: ChannelAuthorityMode, asset: CollectedDataAsset, *, with_jammer: bool = True
) -> ScenarioSpec:
    """``a -> b`` replaying ``asset`` under ``mode``, with a co-channel jammer by default."""
    builder = ScenarioBuilder("measured-link", duration_s=0.5).with_profiles(
        terminal_profile("node-a", channel_mode=mode),
        terminal_profile("node-b", channel_mode=mode),
        jammer_profile(),
    )
    builder.with_node("a", "node-a", (0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", (60.0, 0.0, 1.5))
    builder.with_link("a", "b")
    builder.with_flow("f", "a", "b")
    if with_jammer:
        builder.with_node("j", "jammer", (60.0, 80.0, 10.0))
        builder.with_jammer("barrage", "j")
    return builder.with_data_binding(asset, "a", "b").build()


def control_binding(
    instance_id: str,
    manifest: PluginManifest,
    *,
    scope: ControlScope | None = None,
    trigger: TriggerPolicy | None = None,
    params: Mapping[str, Any] | None = None,
) -> PluginBinding:
    return PluginBinding(
        instance_id=instance_id,
        plugin_id=manifest.plugin_id,
        plugin_version=manifest.version,
        scope=scope if scope is not None else ControlScope(all_nodes=True),
        trigger=trigger
        if trigger is not None
        else TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0),
        params=dict(params or {}),
    )


def with_control(spec: ScenarioSpec, *bindings: PluginBinding) -> ScenarioSpec:
    return spec.model_copy(
        update={"plugin_bindings": {**spec.plugin_bindings, **{b.instance_id: b for b in bindings}}}
    )


# --------------------------------------------------------------------------
# Plugin catalog
# --------------------------------------------------------------------------


def lenient_sensing() -> PluginManifest:
    """The official ``sensing`` policy manifest with the lenient request budget."""
    from plugins_examples import spectrum_sensing_manifest

    return spectrum_sensing_manifest().model_copy(update={"timeout_ms": LENIENT_MS})


def lenient_hop(*, delay_s: float = 0.0505) -> PluginManifest:
    """The official ``spectrum_control`` hop policy manifest, ``in_process``, lenient budget."""
    from plugins_examples import anti_jamming_hop_manifest
    from wsim.contracts import ExecutionIsolation

    return anti_jamming_hop_manifest(
        decision_delay_s=delay_s, isolation=ExecutionIsolation.IN_PROCESS
    ).model_copy(update={"timeout_ms": LENIENT_MS})


def lenient_plugins(
    materialized: MaterializedPlugin | None = None, policy: PolicyFactory | None = None
) -> PluginCatalog:
    """The official plugins with a control request budget a loaded host cannot miss.

    The official manifests give a control request 500 ms. Under concurrency on a shared machine
    that is a budget a healthy policy can lose to thread scheduling alone, and a lost budget is a
    fallback action — so the concurrency tests raise it, as the control bridge tests do.
    ``materialized`` and ``policy`` swap in doubles for the patch antenna and the MARL policy.
    """
    from dataclasses import replace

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
    batches in flight than it has slots would be seen doing so; the count is what a test reads.
    ``hold_s`` is wall-clock time inside a test double, never inside a simulation.
    """

    def __init__(self, *, hold_s: float = 0.02, shared: dict[str, Any] | None = None) -> None:
        self._inner = PerTargetMarlPowerPolicy()
        self._hold_s = hold_s
        self._shared = shared if shared is not None else {"active": 0, "peak": 0, "batches": 0}
        self._lock = threading.Lock()

    @property
    def stats(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._shared)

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
            self._shared["active"] += 1
            self._shared["peak"] = max(self._shared["peak"], self._shared["active"])
            self._shared["batches"] += 1
        try:
            time.sleep(self._hold_s)
            return self._inner.on_tick_batch(
                sim_time_s, target_views, target_states, blackboard_in, target_rngs, params
            )
        finally:
            with self._lock:
                self._shared["active"] -= 1

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return self._inner.fallback_batch(sim_time_s, target_ids, reason)


def holding_policy_factory(
    hold_s: float = 0.02, shared: dict[str, Any] | None = None
) -> PolicyFactory:
    def build() -> PerTargetMarlPowerPolicy:
        return HoldingPolicy(hold_s=hold_s, shared=shared)  # type: ignore[return-value]

    return build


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
        self.fail: bool = False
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


def wait_until(condition: Callable[[], bool], *, timeout_s: float = 120.0) -> None:
    """Wait for a state the background workers reach; fail if they do not reach it in time."""
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("the gateway did not reach the expected state in time")
        time.sleep(0.005)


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


# --------------------------------------------------------------------------
# Files an author writes
# --------------------------------------------------------------------------

#: A vendor radio-telemetry log: one row per link sample, as the official adapter reads it.
VENDOR_CSV = (
    "time_ms,radio_a,radio_b,port_a,port_b,rssi_dbm,noise_dbm,snr_db\n"
    "0,BS-1,MS-7,0,2,-71.3,-101.2,29.9\n"
    "250,BS-1,MS-7,0,2,-72.0,-101.0,29.0\n"
)
#: The ``Binding Map`` that maps the vendor's radios and ports onto the ``a -> b`` link.
VENDOR_BINDING = {
    "raw_to_node_id": {"BS-1": "a", "MS-7": "b"},
    "raw_to_interface_id": {"0": "rf0", "2": "rf1"},
}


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


def ordinary_user(store: SqliteArtifactStore) -> UserRecord:
    """The ordinary account of ``store``: the one named ``researcher``, or a new one — so
    fixtures that share a store present the same account instead of colliding on the name."""
    found = store.get_user_by_username("researcher")
    return found if found is not None else make_user(store)


def make_access_token(store: SqliteArtifactStore, user: UserRecord, *, name: str = "tests") -> str:
    """One access token of ``user``; its text is returned once, as the console returns it."""
    _, value = identity.create_access_token(store, user, user.user_id, name)
    return value


# --------------------------------------------------------------------------
# Gateway harnesses
# --------------------------------------------------------------------------


#: The compute host the dual-host tests simulate: x86_64 with an RTX 5090.
COMPUTE_HOST: dict[str, Any] = {
    "host_arch": "linux/amd64",
    "gpu_model": "NVIDIA GeForce RTX 5090",
}


def make_service(
    store: SqliteArtifactStore,
    *,
    executor: RunExecutor | None = None,
    gpu_worker_slots: int = 2,
    max_job_workers: int = 2,
) -> GatewayService:
    """A gateway service on ``store`` that presents itself as the x64 + RTX 5090 compute host."""
    from wsim.contracts.enums import CpuArch

    return GatewayService(
        store,
        executor=executor,
        host_arch=CpuArch(COMPUTE_HOST["host_arch"]),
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
