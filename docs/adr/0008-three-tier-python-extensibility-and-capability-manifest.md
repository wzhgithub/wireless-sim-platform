---
status: accepted
---

# Three-tier Python extensibility, engine capability manifest, and canonical materialized IRs

To maximize configurability and extensibility without violating ADR-0001's frozen C++ hot path, Python extension is structured into three orthogonal tiers: declarative `Engine Primitive` composition, pure deterministic `Materialized Plugin` modules compiled into four versioned `Materialized IR` formats (`AntennaGainGrid`, `ChannelTraceTensor`, `PerLookupTable`, `DiscreteEventStream`), and low-frequency `Control Policy Plugin` hooks. Internally, the C++ `Simulation Engine` keeps modular `ModelFactory` registration and publishes a versioned `Engine Capability Manifest` declaring primitive schemas, observables, and `Control Knob` metadata (`apply_boundary` and `dirty_graphs`); Python plugins bind against capability subsets via SemVer rather than a single engine baseline ID, and `Materialized Plugin` outputs are deduplicated through a content-addressed cache.

## Considered Options

- **Three-tier Python extensibility + self-describing Engine Capability Manifest + 4 Canonical Materialized IRs (chosen)**: Covers custom antennas, propagation/ray-tracing (e.g., Sionna-RT), PER curves, traffic, faults, jammer schedules, and reusable `Scenario Preset` bundles purely in Python/GPU while converging C++ ingestion onto four stable readers and decoupling minor engine upgrades from existing plugins.
- **Narrow 4-role Python shell with hand-maintained schemas and hardcoded baseline lock**: Rejected because custom antenna/channel/traffic/fault models get trapped between frozen C++ and static scripts, and every minor C++ addition breaks plugin compatibility metadata.
- **Per-packet Python callbacks or arbitrary plugin-defined file formats**: Rejected because per-packet callbacks violate ADR-0001 and ad-hoc file formats fragment the C++ engine.

## Consequences

- `ScenarioSpec` models wireless-universal domains (`environment`, `node_profiles/nodes`, `logical_links`, `traffic_flows`, `jammers`, `faults`, `data_bindings`, `plugin_bindings`) as typed first-class sections referencing primitives or materialized plugins via `{type, version, params}`, and `Scenario Preset` composition restricts overrides to explicit ID-keyed merges before hashing the fully expanded spec.
- Every writable `Control Knob` commits atomically at its declared `apply_boundary` and automatically triggers incremental dual-graph recomputation for its `dirty_graphs` before subsequent PHY adjudication.
- All `Materialized Plugin` implementations must be pure deterministic functions so repeated parameter sweeps reuse expensive GPU/CPU materializations from the content-addressed cache with full digest provenance in `BuildPlan` and `RunManifest`.
