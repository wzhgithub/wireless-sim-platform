# Official reference plugins

One `Python Plugin` per `PluginKind`, showing how the platform is extended **without touching the
`Simulation Engine`**. Each plugin depends only on frozen public seams — the plugin contracts
in `wsim.contracts.protocols`, the canonical `Materialized IR` codecs and the
`TickBatchRequest` / `TickBatchResponse` models.

| `PluginKind` | Plugin | `plugin_id` | Extends the platform through |
| --- | --- | --- | --- |
| `DataAdapterPlugin` | `VendorTelemetryAdapter` | `plugins_examples.vendor_telemetry` | `ingest_asset` (Seam S3) |
| `MaterializedPlugin` | `DirectionalPatchAntennaPlugin` | `plugins_examples.patch_antenna` | `ANTENNA_GAIN_GRID` IR |
| `MaterializedPlugin` | `RayTracedChannelPlugin` | `plugins_examples.ray_traced_channel` | `CHANNEL_TRACE_TENSOR` IR (Sionna-RT / CuPy shim) |
| `MaterializedPlugin` | `MeasuredReplayPlugin` | `plugins_examples.measured_replay` | A `Collected Data Asset` replayed as `CHANNEL_TRACE_TENSOR` or `PER_LOOKUP_TABLE` IR |
| `ScenarioGeneratorPlugin` | `MeshScenarioGenerator` | `plugins_examples.mesh_scenario_generator` | `generate(params, rng) -> ScenarioSpec` |
| `ControlPolicyPlugin` | `SpectrumSensingPolicy` | `plugins_examples.spectrum_sensing` and `spectrum.sensing` | `sensing` stage, writes the `Control Blackboard` |
| `ControlPolicyPlugin` | `AntiJammingHopPolicy` | `plugins_examples.anti_jamming_hop` | `spectrum_control` stage, writes `radio.center_freq_hz` |
| `ControlPolicyPlugin` | `TxPowerControlPolicy` | `spectrum.power_control` | `spectrum_control` stage, writes `radio.tx_power_dbm` on terminals |
| `ControlPolicyPlugin` | `ReactiveJammingPolicy` | `jam.reactive` | `spectrum_control` stage, writes `radio.tx_power_dbm` on jammers |
| `ControlPolicyPlugin` | `PerTargetMarlPowerPolicy` | `plugins_examples.per_target_marl_power` | `per_target` power / MCS control on a `shared_gpu_pool` |
| `ControlPolicyPlugin` | `TrainedMcsPolicy` | `plugins_examples.trained_mcs` | MCS chosen by a network trained beforehand, computed in batch on the device the host has |
| `AnalyzerPlugin` | `ComparisonAnalyzerPlugin` | `plugins_examples.comparison_analyzer` | `analyze(manifest, parquet_dir) -> dict` |
| `AnalyzerPlugin` | `DeliveryStatsAnalyzer` | `analyzer.delivery_stats` | `analyze(manifest, parquet_dir) -> dict` |

Every module has a `<name>_manifest()` builder returning its `PluginManifest`, and
`plugins_examples.official_manifests()` returns them all keyed by `(plugin_id, version)`. The ids
the official `Scenario Preset` bundles in `presets_examples/` name — `spectrum.sensing`,
`spectrum.power_control`, `jam.reactive`, `analyzer.delivery_stats` — are all registered here, so
any scenario referencing a bundle compiles against `wsim.scheduler.official_plugins()`, the registry
the command line and the gateway serve by default.

```python
from plugins_examples import official_manifests

manifests = official_manifests()
```

## Data adapter: a vendor telemetry log

A field tool exports `time_ms, radio_a, radio_b, port_a, port_b, rssi_dbm, noise_dbm, snr_db`.
The adapter converts the time to seconds, maps every raw id through the `Binding Map`, takes
`rssi_dbm` as the reference signal power `S(t)` and `noise_dbm` as `N+I`, and derives the SINR. A
vendor `snr_db` column is cross-checked against that derivation. Because the asset carries `S(t)`
and `N+I` throughout, it can back a `MEASURED_SINR_TRACE` Radio Interface under co-channel
interference (`ΔPSD`, ADR-0006).

```python
from wsim.adapters import ingest_asset
from wsim.contracts import BindingMap, DataAlignmentPolicy
from plugins_examples.data_adapters import VendorTelemetryAdapter

asset = ingest_asset(
    VendorTelemetryAdapter(),
    "field/telemetry.csv",
    "vendor-link-01",
    "1.0.0",
    BindingMap(
        raw_to_node_id={"BS-1": "a", "MS-7": "b"}, raw_to_interface_id={"0": "rf0", "2": "rf1"}
    ),
    DataAlignmentPolicy(),
    store,
)
```

## Materialized plugins

All three are pure functions of `(params, seed)` — the replay plugin of `params` alone — so
`MaterializationRunner` computes each invocation once and serves it from the content-addressed
`MaterializationCache` afterwards.

**Patch antenna.** `A(θ) = peak + 10·log10(max(cos^q(θ), 10^(−front_to_back/10)))`, with `q` chosen
so the main lobe is 3 dB down at `beamwidth_3db_deg`. Bind the plugin and give the Radio Interfaces
that should use it the `ant.directional.v1` slot; the engine binds the plan's antenna grid to every
directional antenna of the plan.

```python
from wsim.compiler import compile_scenario
from wsim.materializer import MaterializationRunner
from plugins_examples.patch_antenna import DirectionalPatchAntennaPlugin, PATCH_ANTENNA

spec = spec.model_copy(
    update={
        "plugin_bindings": {
            **spec.plugin_bindings,
            "patch-antenna": PluginBinding(
                instance_id="patch-antenna", plugin_id=PATCH_ANTENNA, plugin_version="1.0.0"
            ),
        }
    }
)
plan = compile_scenario(
    spec,
    capability,
    plugins=manifests,
    store=store,
    materialized_plugins={(PATCH_ANTENNA, "1.0.0"): DirectionalPatchAntennaPlugin()},
    materializer=MaterializationRunner(store),
)
```

**Ray-traced channel.** A deterministic ray tracer in the image method (direct ray, ground
reflection, single-bounce scatterers), evaluated for every `(link, time)` in one vectorised pass.
It is the shim that keeps a GPU ray-tracing toolchain out of the runner: it runs once at compile
time and leaves only a canonical `CHANNEL_TRACE_TENSOR` behind. Set `backend` to `"numpy"` or
`"cupy"`; a backend that is not installed is an error, never a silent fallback, because that would
change the cached result. `wsim.gpu_pool.detect_compute_device()` reports whether PyTorch, CUDA or
CuPy are available, for provenance only.

```python
params = {
    "links": [
        {
            "src_node_id": "a",
            "src_interface_id": "rf0",
            "dst_node_id": "b",
            "dst_interface_id": "rf0",
            "distance_m": 60.0,
            "src_height_m": 1.5,
            "dst_height_m": 1.5,
        }
    ],
    "frequency_hz": 2.4e9,
    "sample_times_s": [0.0, 1.0],
    "backend": "numpy",
}
```

**Measured replay.** `MeasuredReplayPlugin` turns a `Collected Data Asset` that `wsim ingest`
registered into the `Materialized IR` the engine reads: a `LINK_LOSS_OR_SNR` asset becomes a
`CHANNEL_TRACE_TENSOR`, a `PER_BLER_TABLE` asset a `PER_LOOKUP_TABLE`. There is nothing to compute —
the adapter already wrote the asset in the canonical layout — so the plugin draws no random number.
It reads the asset through the store's `verify_file_sha256`, which refuses a file that was damaged
after it was ingested. The plugin is built before any store exists, so `MaterializationRunner` hands
it the store right before each `materialize` call, through the optional `bind_store(store)` hook.

A scenario replays an asset by binding it in `data_bindings` and naming it in one plugin binding:

```yaml
data_bindings:
  - asset_id: measured-link-loss
    asset_version: 1.0.0
    binding_map:
      raw_to_node_id: {node-a: a, node-b: b}
      raw_to_interface_id: {port-0: rf0, port-1: rf0}
plugin_bindings:
  replay-measured-loss:
    instance_id: replay-measured-loss
    plugin_id: plugins_examples.measured_replay
    plugin_version: 1.0.0
    params: {asset_id: measured-link-loss}
```

Radio Interfaces with `channel_mode: measured_loss_trace` then take their loss from that trace and
from nothing else: the environment's propagation model must be `prop.passthrough.v1`, and the run's
`Confidence Level` is `hybrid_calibrated`. `scenarios_examples/measured_link_replay.yaml` is a
complete example, from the raw export to the run.

**The two channel tracers of the Digital Twin.** `GeometryPropagationMaterializer`
(`plugins_examples.geometry_propagation`) is the built-in ray caster. For every link of
`params["links"]` it casts a ray at every time of `params["sample_times_s"]` over the venue's
obstacles, from where each end stands at that instant — an end may name a mobility
(`src_mobility`, `dst_mobility`, as `mob.waypoints.v1` names a route and a speed) and walk its
route while it is traced — and writes the path loss at each sample, with what each blocked sample
met recorded in the file's metadata. `SionnaRtMaterializer` (`plugins_examples.sionna_rt_channel`)
shares that schema and delegates to Sionna RT where it is installed, falling back on the ray
caster where it is not. A scenario binds either by its id and version; the two campus walk
examples bind the ray caster.

*Why the two are at version `1.1.0`.* Their manifests changed when a traced link learned to follow
an end that walks: the links of `config_schema` gained `src_mobility` and `dst_mobility`. A store
keeps one manifest to a `(plugin_id, version)` and refuses to overwrite it, and every compile
registers the official manifests in the store — so had the two stayed at `1.0.0`, a store seeded
by the earlier build would have refused every compile of this one with `ARTIFACT_INTEGRITY_ERROR`.
A plugin whose manifest changes therefore takes a version of its own, as these two did: `1.0.0`
traced a link whose ends stood still, `1.1.0` follows one that walks, and every other official
plugin keeps the shared `PLUGIN_VERSION`. The registry serves `1.1.0` of them alone. A scenario
written before may bind a tracer by a range — `plugin_version: ^1.0.0` resolves to the newest
version the registry offers inside it — and one that names `1.0.0` exactly is answered as a version
the host no longer serves, with the version it does serve. What a store seeded by the earlier build
holds under `1.0.0` stays there and is never resolved to.

## Scenario generator

`MeshScenarioGenerator` lays out 64 heterogeneous nodes by default — 4 dual-interface relays, 32
TDMA access terminals, 2 CSMA gateways, 24 backhaul terminals and 2 passive monitors — joined by
124 `Logical Links` (about ``2N``). Positions jitter with the injected
`DeterministicRng`, so the same parameters and seed give the same `ScenarioSpec` everywhere.

```python
from plugins_examples.scenario_generator import MeshScenarioGenerator
from wsim.store import SeededRng

spec = MeshScenarioGenerator().generate(
    {"control": "marl_power", "directional_backhaul": True}, SeededRng(42, "scenario")
)
```

## Control policies

All five are tick-batched: one call per `(sim_time_s, stage)` for every target of the instance's
`Control Scope`. They read no clock and no unseeded generator; the only random numbers come from
the per-target sub-RNGs the platform injects.

| Policy | Stage | Mode | Reads | Writes |
| --- | --- | --- | --- | --- |
| `SpectrumSensingPolicy` | `sensing` | `centralized` | `interference_dbm`, `noise_dbm`, `sinr_db`, `center_freq_hz` | blackboard topic `spectrum_occupancy` |
| `AntiJammingHopPolicy` | `spectrum_control` | `centralized` | `spectrum_occupancy`, `center_freq_hz` | `radio.center_freq_hz` |
| `TxPowerControlPolicy` | `spectrum_control` | `centralized` | `spectrum_occupancy`, `sinr_db`, `tx_power_dbm` | `radio.tx_power_dbm` |
| `ReactiveJammingPolicy` | `spectrum_control` | `centralized` | `spectrum_occupancy`, `center_freq_hz`, `tx_power_dbm` | `radio.tx_power_dbm` |
| `PerTargetMarlPowerPolicy` | `spectrum_control` | `per_target` | `sinr_db`, `interference_dbm`, `packet_error_ratio`, `queue_depth` | `radio.tx_power_dbm`, `radio.mcs` |

The sensing and hop policies form a two-stage loop. For every Radio Interface in its scope the
sensing stage publishes `{"jammed", "jammed_band_hz", "i_over_n_db", ...}`. Right after a frequency
change the estimate is marked `stale`, because the engine reports the interference of the *most
recent* reception and the *current* channel separately. The hop stage reads the estimates at the
same virtual timestamp and moves every co-channel Radio Interface in its scope to the first
frequency of `hop_sequence_hz` that is clear of all jammed bands — both ends of a link together.
Its decisions take effect `decision_delay_s` (Δt) later, at the knob's own boundary.

Scope both policies to the **victims** (for example `ControlScope(subnet_ids=("alpha",))`): an
interface is hopped when it operates inside a reported jammed band, and a jammer's own interface
would be moved too if it were in scope.

**Terminal power control (`spectrum.power_control`).** The controller the `wsim.tdma-backbone`
bundle binds, scoped to terminals. For every Radio Interface of its batch it compares the SINR of
the most recent adjudicated reception with `target_sinr_db` (12 dB) and moves the transmit power
that error is worth, in whole steps of `power_step_db` (1 dB), at most three steps per decision,
kept inside `[min_tx_power_dbm, max_tx_power_dbm]`. It starts from the power the view reports
(`initial_tx_power_dbm` when the engine reports none). While the sensing stage's estimate for the
interface reports a jammed, fresh band, it never raises the power — a jammed band is not won by
transmitting louder. An interface with no SINR yet, or already at the commanded power, is left
alone, and its fallback changes nothing.

**Reactive jamming (`jam.reactive`).** The jammer controller the `wsim.red-blue-jamming` bundle
binds, scoped to jammer Radio Interfaces on a `Control Scope` disjoint from the blue terminals'.
The bundle triggers it with the built-in `jamming_decision` windowed event (a decision is called
for in every window — whether anything changes is the policy's decision, made from the `Control
Blackboard` — and `min_cooldown_ms` bounds how often it runs). The policy stands by at
`standby_tx_power_dbm` (0 dBm) until some *other* Radio Interface — any blackboard target that is
not one of its own — publishes a fresh `spectrum_occupancy` estimate naming a centre frequency
inside the jammer's band and reporting a SINR (a reception was adjudicated there, so a victim link
is active); then it transmits at its active power (`active_tx_power_dbm` when given, else the
power the view reports, else `initial_tx_power_dbm`, 30 dBm). The level is remembered in the state
the policy returns, so standing by never loses it. Its fallback keeps whatever the interface is
doing.

```python
from plugins_examples.control_policies import PerTargetMarlPowerPolicy
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.runtime import TickBatchedControlBridge

# in_process
bridge = TickBatchedControlBridge(plan, manifests, plugins={key: policy})
# a real, isolated worker process (manifest.isolation = SUBPROCESS_IPC)
bridge = TickBatchedControlBridge(plan, manifests)
# a bounded pool shared by every Runner (manifest.isolation = SHARED_GPU_POOL)
pool = SharedGpuInferencePool(max_slots=2, policies={key: PerTargetMarlPowerPolicy})
bridge = TickBatchedControlBridge(plan, manifests, gpu_pool=pool)
```

`PerTargetMarlPowerPolicy` evaluates a fixed-weight network for the whole batch in one vectorised
pass. Each agent keeps its own state and draws from its own sub-RNG; its actions are quantised (an
integer MCS, power on a dB grid), so they are identical on a CPU and on an accelerator.

**A policy trained beforehand (`plugins_examples.trained_mcs`).** `TrainedMcsPolicy` is the example
of the second step of ADR-0016: a network whose weights were trained offline, run in batch on the
device the host has. It makes one decision the platform already makes by policy — which MCS each
Radio Interface transmits with — from the four observables above and whether the SINR was reported
at all.

- *The interface.* A policy says it computes with a model by offering `bind_device(device)`. The
  platform then hands it the device the host has before its first batch, on every slot the
  `SharedGpuInferencePool` builds it on and wherever else the platform builds the policy that
  decides: `cuda:0` where PyTorch reports CUDA, `cpu` elsewhere. A copy the control bridge keeps
  only to answer a pooled or isolated policy's fallbacks never computes a batch, and is handed the
  CPU of the host instead, so that none of its weights sits on the device outside the pool's slots.
  `device.torch_device()` is the `torch.device` to move the weights and the batches to, or `None`
  where PyTorch is not installed — the policy then computes with NumPy. `wsim.gpu_pool.ModelPolicy`
  is the protocol; `docs/guide/接入自己的模型.md` is the guide, in Chinese, to plugging in a model
  of your own.
- *The weights.* `policy_weights/<sha256>.json`: a canonical JSON document whose SHA-256 is its
  name. `SHIPPED_WEIGHTS_SHA256` in the policy's module names the weights this version runs;
  `load_weights` refuses a file that does not hash to its digest, and a file that changes is
  another digest. Train them again with `python -m plugins_examples.train_trained_mcs` (a seeded
  generator, a few seconds on the CPU); the same seed on the same host with the same PyTorch gives
  the same weights.
- *What it learned.* The MCS of the highest expected payload rate under the engine's own error
  model (`PhyConfig`), for a channel observed with 1.5 dB of noise. On states it never saw it
  picks that MCS in 91% of cases and keeps 99% of the throughput an oracle knowing the channel
  would have had — which is as much as the noise allows.
- *The record.* The `RunManifest` of a run says, in `model_policies`, which device each such policy
  was handed and the digest of the weights it ran. For a policy the inference pool serves, the
  bridge reads it from the pool itself, so the record names the device the batches were computed
  on — on a gateway, the pool of the job that ran it.
- *What it steers.* An interface is told an MCS from the SINR of its own most recent reception. An
  interface that only transmits has none to read and is left alone; steering it from what its
  receiver measured would take the two ends sharing that measurement, which the example does not.
- *Where it is registered.* In the platform's default registry, so a scenario binds it by
  `plugins_examples.trained_mcs` at version `1.0.0` with nothing registered by the host:
  `official_plugins()` in `wsim/scheduler/official.py` lists `TrainedMcsPolicy` under
  `control_plugins` — the copy the control bridge keeps to answer its fallbacks — and under
  `pool_policies` — the factory the `SharedGpuInferencePool` builds on every slot it serves the
  policy on — and `official_manifests()` offers its manifest for that reason (a manifest offered
  without its implementation would let a scenario compile and then run with every decision
  answered by a fallback; a test holds the registry to that). It runs through the inference pool,
  so wherever it runs there is one: the scheduler builds a pool per experiment from
  `pool_policies` (`wsim experiment` runs it that way), and the gateway serves each job's batches
  in a pool of its own on the host's slots. `wsim validate` and `wsim compile` accept a scenario
  that binds it. `wsim run`, which makes one local run without a pool, refuses it as it refuses
  every `shared_gpu_pool` policy, saying that a pool is needed.

PyTorch is an optional extra, never installed with the core: `uv sync --extra torch`. Without it
the platform imports none, and the policy computes on the CPU with NumPy.

```python
from plugins_examples.trained_mcs_policy import TrainedMcsPolicy
from wsim.gpu_pool import SharedGpuInferencePool, model_compute_device

policy = TrainedMcsPolicy()
policy.bind_device(model_compute_device())  # what the pool does on every slot it builds it on
assert policy.computes_with in {"torch", "numpy"}
**Handover between satellites (`plugins_examples.handover_satellite`).** The policy a scenario with
a `Constellation` binds to move a `Terminal Node` from one `Satellite Node` to another (ADR-0015;
Q32). It runs in a stage of its own, `satellite_handover`, beside the stage `mobility_handover` of
the 3GPP Event A3 policy `plugins_examples.handover_a3`, which hands a terminal between stations on
the ground. Both write `routing.next_hop` on the terminal, so a scenario binds one of the two over
a terminal and the compiler refuses both. The policy is `centralized`, reads no clock, draws no
random number and keeps what it remembers in the state it returns.

The policy is in the platform's default catalogue, `wsim.scheduler.official_plugins()`: its
manifest and its implementation are both served there, as those of every other control policy
are. A scenario that binds it by its id and version therefore needs no plugin set of its own — it
runs from the command line, in the gateway and in an experiment as it is.

For every terminal in its scope it reads the engine's view of it: which satellite serves it, the
power it receives on the downlink from each satellite whose beams hold it, the elevation of each
satellite it observes, whether each is visible, and the satellites a `Logical Link` joins it to. A
satellite is a target when it is linked to the terminal, visible, at or above `min_elevation_deg`
(10° by default) and reaching the terminal with one of its beams. The terminal is handed to the
strongest target once it has received it `hysteresis_db` (3 dB) stronger than the satellite serving
it for `time_to_trigger_s` (1 s), and once it has been with that satellite for `min_time_of_stay_s`
(10 s). With `prefer_higher_satellite` set, only a satellite standing higher than the serving one
is a target, and the highest is chosen. When the satellite serving the terminal no longer reaches
it — its beams have swept past the terminal, it has set, or it has sunk below the floor — the
terminal is handed over at the policy's next decision without waiting, so that it is not left with
a satellite that cannot serve it. Every number is a parameter of the binding, to be found by
experiment. A change of beam under one satellite is not the policy's: it follows the terminal's
place beneath the moving beams, and the engine counts it apart from a change of satellite.

```yaml
plugin_bindings:
  satellite-handover:
    instance_id: satellite-handover
    plugin_id: plugins_examples.handover_satellite
    plugin_version: 1.0.0
    scope: {all_nodes: true}
    trigger: {kind: periodic, interval_ms: 100.0}
    params: {hysteresis_db: 3.0, time_to_trigger_s: 1.0, min_time_of_stay_s: 10.0}
```

## Analyzers

`ComparisonAnalyzerPlugin` reads the packet trace a run archived and returns delivery ratio, mean
SINR, failure-reason breakdown and — with a baseline run — the diff and a verdict. `parquet_dir` is
the artifact store root, or a flat directory holding `packet_trace.parquet`.

```python
from plugins_examples.analyzers import ComparisonAnalyzerPlugin

report = ComparisonAnalyzerPlugin(baseline=baseline_manifest).analyze(manifest, store.root)
assert report["comparison"]["verdict"] in {"improved", "unchanged", "regressed"}
```

`DeliveryStatsAnalyzer` (`analyzer.delivery_stats`, the report the preset bundles name as their
default analyzer) reads the same trace and stands alone: totals (packets sent and delivered end to
end, the delivery ratio, the mean end-to-end delay in milliseconds), one entry per flow sorted by
flow id, and the failure-reason counts. No baseline run is needed, so the report carries neither
one nor a comparison.

```python
from plugins_examples.analyzers import DeliveryStatsAnalyzer

report = DeliveryStatsAnalyzer().analyze(manifest, store.root)
assert report["totals"]["packets_delivered"] <= report["totals"]["packets_sent"]
```

## Rules for plugin authors

- **Versions.** A manifest is immutable at its version: a change to `config_schema`, the
  entrypoint or any other field is a new version, since a store refuses the same version with
  another manifest. The registry decides what is served — a binding naming a version it does not
  offer is unresolved, whatever a store holds under that version — and a binding may name a range
  (`^1.0.0`, `>=1.0.0,<2.0.0`), which the compiler resolves to the newest version the registry
  offers inside it.
- **Determinism.** Never read a clock or an unseeded generator. Take every random number from the
  injected `DeterministicRng`.
- **State.** Return all state a policy needs later in `updated_states_by_target`; the platform
  holds it and hands it back at the next batch. Keep nothing in instance attributes.
- **Single writer.** Write only the `Control Knob` fields and blackboard topics the manifest
  declares, on targets inside the `Control Scope`. Anything else raises `SingleWriterConflictError`
  and fails the run.
- **JSON data.** Values that cross a plugin — knob values, state, blackboard values — must be JSON
  data; NumPy scalars are converted.
- **Fallback.** `fallback_batch` must be a pure, immediate safe action: the runner calls it when a
  batch exceeds `timeout_ms` or raises.

## Tests

The boundary tests of these plugins live in `tests/test_control_and_replay/`
(`test_reference_plugins.py` for GC-6, `test_gc4_control_loop.py` for GC-4,
`test_official_preset_plugins.py` for the two preset controllers and the delivery report), those of
the measured-replay plugin in `tests/test_store_and_materializer/test_measured_replay.py`, those of
the policy trained beforehand and of its registration in the default registry in
`tests/test_control_and_replay/test_trained_mcs_policy.py`, and the bundles they serve in
`tests/test_compiler/test_official_presets.py` and `tests/test_gateway_and_cli/test_examples.py`;
`tests/test_gateway_and_cli/test_gateway_trained_policy.py` runs a scenario under that policy
through the gateway:
the handover between satellites in `tests/test_satellite/test_satellite_handover_policy.py` — which
holds too the guard that the default catalogue implements every control policy it declares, and
that a scenario binding the policy runs under it — and the
bundles they serve in `tests/test_compiler/test_official_presets.py` and
`tests/test_gateway_and_cli/test_examples.py`:

```sh
uv run pytest tests/test_control_and_replay/ tests/test_store_and_materializer/test_measured_replay.py
```
