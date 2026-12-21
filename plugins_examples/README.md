# Official reference plugins

One `Python Plugin` per `PluginKind`, showing how the platform is extended **without touching the
C++ `Simulation Engine`**. Each plugin depends only on frozen public seams — the plugin contracts
in `wsim.contracts.protocols`, the canonical `Materialized IR` codecs and the
`TickBatchRequest` / `TickBatchResponse` models.

| `PluginKind` | Plugin | `plugin_id` | Extends the platform through |
| --- | --- | --- | --- |
| `DataAdapterPlugin` | `VendorTelemetryAdapter` | `plugins_examples.vendor_telemetry` | `ingest_asset` (Seam S3) |
| `MaterializedPlugin` | `DirectionalPatchAntennaPlugin` | `plugins_examples.patch_antenna` | `ANTENNA_GAIN_GRID` IR |
| `MaterializedPlugin` | `RayTracedChannelPlugin` | `plugins_examples.ray_traced_channel` | `CHANNEL_TRACE_TENSOR` IR (Sionna-RT / CuPy shim) |
| `ScenarioGeneratorPlugin` | `MeshScenarioGenerator` | `plugins_examples.mesh_scenario_generator` | `generate(params, rng) -> ScenarioSpec` |
| `ControlPolicyPlugin` | `SpectrumSensingPolicy` | `plugins_examples.spectrum_sensing` | `sensing` stage, writes the `Control Blackboard` |
| `ControlPolicyPlugin` | `AntiJammingHopPolicy` | `plugins_examples.anti_jamming_hop` | `spectrum_control` stage, writes `radio.center_freq_hz` |
| `ControlPolicyPlugin` | `PerTargetMarlPowerPolicy` | `plugins_examples.per_target_marl_power` | `per_target` power / MCS control on a `shared_gpu_pool` |
| `AnalyzerPlugin` | `ComparisonAnalyzerPlugin` | `plugins_examples.comparison_analyzer` | `analyze(manifest, parquet_dir) -> dict` |

Every module has a `<name>_manifest()` builder returning its `PluginManifest`, and
`plugins_examples.official_manifests()` returns them all keyed by `(plugin_id, version)`.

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

Both are pure functions of `(params, seed)`, so `MaterializationRunner` computes each invocation
once and serves it from the content-addressed `MaterializationCache` afterwards.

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

All three are tick-batched: one call per `(sim_time_s, stage)` for every target of the instance's
`Control Scope`. They read no clock and no unseeded generator; the only random numbers come from
the per-target sub-RNGs the platform injects.

| Policy | Stage | Mode | Reads | Writes |
| --- | --- | --- | --- | --- |
| `SpectrumSensingPolicy` | `sensing` | `centralized` | `interference_dbm`, `noise_dbm`, `sinr_db`, `center_freq_hz` | blackboard topic `spectrum_occupancy` |
| `AntiJammingHopPolicy` | `spectrum_control` | `centralized` | `spectrum_occupancy`, `center_freq_hz` | `radio.center_freq_hz` |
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

```python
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

## Analyzer

`ComparisonAnalyzerPlugin` reads the packet trace a run archived and returns delivery ratio, mean
SINR, failure-reason breakdown and — with a baseline run — the diff and a verdict. `parquet_dir` is
the artifact store root, or a flat directory holding `packet_trace.parquet`.

```python
from plugins_examples.analyzers import ComparisonAnalyzerPlugin

report = ComparisonAnalyzerPlugin(baseline=baseline_manifest).analyze(manifest, store.root)
assert report["comparison"]["verdict"] in {"improved", "unchanged", "regressed"}
```

## Rules for plugin authors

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
(`test_reference_plugins.py` for GC-6, `test_gc4_control_loop.py` for GC-4):

```sh
uv run pytest tests/test_control_and_replay/
```
