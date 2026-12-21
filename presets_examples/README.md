# Official Scenario Preset bundles

Reusable, versioned `ScenarioPreset` bundles. Each file is one bundle; load it with
`wsim.compiler.load_preset_file` and reference it from a `ScenarioSpec` through `preset_refs`.

| Bundle | File | Demonstrates |
| --- | --- | --- |
| `wsim.tdma-backbone@1.0.0` | `tdma_backbone.yaml` | TDMA terminals / relay / gateway under `PHYSICAL_MODEL`, a `sensing → spectrum_control` loop joined by a `Control Blackboard` topic, and a default analyzer |
| `wsim.measured-link-replay@1.0.0` | `measured_link_replay.yaml` | A `MEASURED_LOSS_TRACE` terminal profile for replaying a measured link |
| `wsim.red-blue-jamming@1.0.0` | `red_blue_jamming.json` | Blue terminal and Red jammer controllers writing the same knob on disjoint scopes |

## Composition rules

Composition is strictly ID-keyed and layered, lowest precedence first: every preset in
`preset_refs` order, then the scenario's own sections. A definition with the same ID replaces the
inherited one as a whole — lists are never concatenated. `remove_ids` drops an inherited entry
explicitly and must name an ID that is present.

A preset carries `node_profiles`, `plugin_bindings`, `default_analyzers` and `remove_ids` only.
The environment, nodes, links, flows, jammers, faults and data bindings always come from the
scenario.

## What a referencing scenario must supply

- **Engine primitives** named by the bundle (`mob.static.v1`, `ant.isotropic.v1`, `mac.tdma.v1`,
  `mac.tx_only.v1`) must exist in the target `EngineCapabilityManifest`.
- **Plugins** named by the bundle (`spectrum.sensing`, `spectrum.power_control`,
  `jam.reactive`, `analyzer.delivery_stats`) must be registered under the same id and version, in
  the `plugins` mapping or the artifact store.
- **Nodes** that use the bundle's profiles, so that every `ControlScope` resolves to a target.
- For `wsim.measured-link-replay`: a passthrough `environment.propagation` model, and a
  `data_bindings` entry binding a `LINK_LOSS_OR_SNR` asset to both endpoints of the measured link.

## Conventions the compiler relies on

- A `MEASURED_LOSS_TRACE` Radio Interface requires a passthrough propagation model, identified by
  its type id (`prop.passthrough.v1`).
- A `JAMMER` node may only mount transmit-only MAC primitives, identified by their type id
  (`mac.tx_only.v1`); any other MAC primitive is treated as receive-capable and rejected.
- A `windowed_event` trigger needs a non-empty `event_kind` and a positive `min_cooldown_ms`.
  Event kinds that name a raw per-packet callback (`on_packet_rx`, `per_packet`, ...) are rejected.
- A `CONTROL_POLICY` binding needs an explicit trigger, and its manifest a `ControlStage`
  placement relative to the backbone `sensing → spectrum_control → resource_schedule → routing`.

```python
from wsim.compiler import compile_scenario, load_preset_file

preset = load_preset_file("presets_examples/tdma_backbone.yaml")
build_plan = compile_scenario(
    scenario, engine_capability_manifest,
    presets={(preset.preset_id, preset.version): preset},
    plugins=registered_plugins,
)
```
