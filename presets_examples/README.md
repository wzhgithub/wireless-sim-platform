# Official Scenario Preset bundles

Reusable, versioned `ScenarioPreset` bundles. Each file is one bundle; reference it from a
`ScenarioSpec` through `preset_refs`, and register the file through `wsim --preset` (or
`store.register_preset`) before compiling.

| Bundle | File | Demonstrates |
| --- | --- | --- |
| `wsim.tdma-backbone@1.0.0` | `tdma_backbone.yaml` | TDMA terminals / relay / gateway under `PHYSICAL_MODEL`, a `sensing → spectrum_control` loop joined by a `Control Blackboard` topic, and a default analyzer |
| `wsim.measured-link-replay@1.0.0` | `measured_link_replay.yaml` | A `MEASURED_LOSS_TRACE` terminal profile for replaying a measured link, with a default analyzer |
| `wsim.red-blue-jamming@1.0.0` | `red_blue_jamming.json` | Blue terminal and Red jammer controllers writing the same knob on disjoint scopes, the Red one on a `jamming_decision` windowed event |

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
  `mac.tx_only.v1`) must exist in the target `EngineCapabilityManifest` — they do in the Python
  reference engine's.
- **Plugins** named by the bundle (`spectrum.sensing`, `spectrum.power_control`, `jam.reactive`,
  `analyzer.delivery_stats`) must be registered under the same id and version. They are: the
  platform's default registry, `wsim.scheduler.official_plugins()` — the one the command line and
  the gateway serve — registers every one of them, so a bundle scenario needs no plugin setup.
- **Nodes** that use the bundle's profiles, so that every `ControlScope` resolves to a target.
- For `wsim.measured-link-replay`: a passthrough `environment.propagation` model, a
  `data_bindings` entry binding a `LINK_LOSS_OR_SNR` asset to both endpoints of the measured link,
  and a plugin binding of `plugins_examples.measured_replay` naming that asset — the plugin that
  carries the trace into the engine. `scenarios_examples/measured_link_replay.yaml` is a complete
  example.
- For `wsim.red-blue-jamming`: a jammer whose controller can act. It owns `radio.tx_power_dbm`,
  and a change of transmit power takes effect at the jammer's next transmit boundary: a pulsed
  jammer (`jammer.pulsed.v1`) reaches one at the end of every pulse, a barrage jammer
  (`jammer.barrage.v1`) transmits without pause and never does.

Ready-made examples that reference the bundles live in `scenarios_examples/`
(`tdma_backbone.yaml`, `red_blue_jamming.yaml`), with their expected results pinned by
`tests/test_gateway_and_cli/test_examples.py`.

## Conventions the compiler relies on

- A `MEASURED_LOSS_TRACE` Radio Interface requires a passthrough propagation model, identified by
  its type id (`prop.passthrough.v1`).
- A `JAMMER` node may only mount transmit-only MAC primitives, identified by their type id
  (`mac.tx_only.v1`); any other MAC primitive is treated as receive-capable and rejected.
- A `windowed_event` trigger needs a non-empty `event_kind` and a positive `min_cooldown_ms`.
  Event kinds that name a raw per-packet callback (`on_packet_rx`, `per_packet`, ...) are rejected;
  `jamming_decision` is one of the events the control bridge evaluates without further declaration.
- A `CONTROL_POLICY` binding needs an explicit trigger, and its manifest a `ControlStage`
  placement relative to the backbone `sensing → spectrum_control → resource_schedule → routing`.

## Running a bundle scenario

From the repository root, with a store outside it:

```sh
uv run wsim validate scenarios_examples/tdma_backbone.yaml \
    --preset presets_examples/tdma_backbone.yaml --store-root "$HOME/wsim-store"
uv run wsim run scenarios_examples/tdma_backbone.yaml \
    --preset presets_examples/tdma_backbone.yaml --store-root "$HOME/wsim-store"
uv run wsim run scenarios_examples/red_blue_jamming.yaml \
    --preset presets_examples/red_blue_jamming.json --store-root "$HOME/wsim-store"
```

`wsim run` prints the run's summary: the `tdma_backbone.yaml` example delivers all 10 packets it
sends, and its power loop steps the terminals' transmit powers down at each decision instant where
a change is still needed; `red_blue_jamming.yaml` delivers 3 of its 5 — the first packets get
through while the red jammer stands by, and once a blue reception has been adjudicated the
jammer's pulses keep the rest from arriving.

## Compiling against a bundle from Python

The default registry of the platform (`official_plugins()`) serves every plugin the bundles name;
registering the bundle file itself is `load_preset_file` plus the store:

```python
from wsim.compiler import compile_scenario, load_preset_file
from wsim.scheduler import official_plugins
from wsim.store import SqliteArtifactStore

preset = load_preset_file("presets_examples/tdma_backbone.yaml")
with SqliteArtifactStore(store_root) as store:
    store.register_preset(preset)
    build_plan = compile_scenario(
        scenario,
        engine_capability_manifest,
        presets={(preset.preset_id, preset.version): preset},
        plugins=official_plugins().manifests,
    )
```

The command line does exactly this: `--preset` registers the bundle file, and `RunExecutor` compiles
against `official_plugins()`.

## Constellations

Beside the `Scenario Preset` bundles, four `Constellation` documents ship as code in
`constellations.py` (ADR-0015). A constellation is a document apart from a `ScenarioSpec`, as a
`Twin Venue` is: it says which satellites there are, and a scenario says what communicates through
them. Every builder is deterministic code, so a constellation built twice has one digest.

| Constellation | Builder | `Orbital Shell` s (altitude, inclination, planes × satellites to a plane) | Satellites | Bands, service / feeder |
| --- | --- | --- | --- | --- |
| `starlink-gen1@1.0.0` | `build_starlink_gen1_constellation` | 550 km, 53°, 72 × 22; 540 km, 53.2°, 72 × 22; 570 km, 70°, 36 × 20; 560 km, 97.6°, 6 × 58 and 4 × 43 | 4,408 | Ku / Ka |
| `leo-1200@1.0.0` | `build_leo_1200_constellation` | 1,200 km, 60°, 6 × 12 | 72 | S / Ka |
| `meo-10000@1.0.0` | `build_meo_10000_constellation` | 10,000 km, 55°, 2 × 5 | 10 | S / Ka |
| `geo@1.0.0` | `build_geo_constellation` | 35,786 km, equatorial, 1 × 1 | 1 | S / Ka |

- **Starlink's first generation** is the four orbital shells it was authorised as. Its fourth
  carries two counts of satellites to a plane, so it is two `Orbital Shell`s of one altitude and
  one inclination. Its `Service Link` is in Ku band. What is not public is assumed and marked so
  in the module: the band of its `Feeder Link`, the payload, and where the four planes of 43
  satellites stand among the six planes of 58. Its shells are named for what they are:
  `shell-550-53`, `shell-540-53.2`, `shell-570-70`, `shell-560-97.6-a` and `shell-560-97.6-b`.
- **The other three** stand at the altitudes 3GPP publishes figures for, so that the model's
  results can be set against TR 38.811 and TR 38.821. They serve in S band, the band of the
  reports' Doppler figures; a copy with `service_band="Ka"` is the Ka-band case. Their plane counts
  are assumptions of the preset.
- **Every preset is transparent** and has one `Feeder Station`, in the city of the park, which is
  assumed to stand near 30° north and 120° east. To run with other stations, another payload or
  another band, copy the preset (`model_copy`) and change the copy.
- **Where each satellite is at the start** follows from the numbers of its shell alone, as
  `wsim.engine_ref.orbits.initial_phase_deg` says. The geostationary satellite is started over the
  meridian of the park.

A run names the constellation it was made with in `RunManifest.constellation_ref`, which is what
`Constellation.ref` gives: `constellation_id@version`.

A scenario names one of the four by that reference alone — `constellation_ref: starlink-gen1@1.0.0` —
and declares its satellites as nodes of role `satellite` that mount `mob.orbit.v1` and claim one
satellite each by an `orbit` (`shell_id`, `plane_index`, `satellite_index`, each counted from zero).
The compiler finds the document among the four above when none is given to it, checks that every
claim names a satellite the constellation has, and writes the document on the `BuildPlan`;
`compile_scenario(..., constellations=...)` names a constellation of the host's own in the same
way. `scenarios_examples/leo_single_pass.yaml` is the smallest complete example. A constellation
sees a satellite from the ground only at or above its `min_elevation_deg`, 10° by default.

The contracts of a constellation are reached as `wsim.contracts.Constellation`, `OrbitalShell`,
`FeederStation` and `PARK_FEEDER_STATION`. `schemas/constellation.schema.json` is the same contract
for a tool outside Python, as the schema of a `Twin Venue` is: each of the four presets above is a
document that file accepts. As with every exported schema, a rule that reads two fields at once is
not written in the file — two `Orbital Shell`s or two `Feeder Station`s under one id, or a phasing
factor that is not below its shell's count of planes. The platform checks those rules when it reads
the document, so a document the file alone accepts can still be refused by
`Constellation.model_validate`.

Instead of the analytic orbits, the places of the satellites may come from a snapshot of two-line
element sets, imported as an `Ephemeris` — a `Collected Data Asset` held by the digest of its
content — by the platform's own adapter `ephemeris`:

```sh
uv run wsim ingest snapshot.txt --adapter ephemeris --asset-id ephemeris-1 \
    --binding binding.json --store-root "$HOME/wsim-store"
```

`binding.json` is the `Binding Map`. Its `raw_to_node_id` names the `Satellite Node` each catalogue
number of the snapshot becomes, and its `raw_time_origin_iso` says at which instant the simulation's
time zero stands, which an element set's epoch needs. A satellite the map does not name is refused,
and so is a map that names one node for two satellites. The adapter samples each satellite once a
second from time zero to ten minutes later; `TleEphemerisAdapter(step_s=…, duration_s=…)` sets
both.
## The places the Digital Twin ships

`venues/` builds the `Twin Venue` documents the Digital Twin opens with — 滨江科创园, 小园区, 实验室
and 厂房 — the scenes made in them, and the high-speed corridor's venue. Each is plain code, so the
platform ships the same documents on every host. 小园区, 实验室 and 厂房 are built by the modules
beside the park's (`campus_small.py`, `lab_studio.py`, `factory_demo.py`), each with its scene.

**滨江科创园** is the park of the reference page
[`数字孪生实验室_滨江科创园.html`](../docs/reference/twin-console/数字孪生实验室_滨江科创园.html)
(ADR-0014), and its geometry is the page's own:

- a core of 800 m × 576 m with **63 buildings**, and **249 backdrop buildings** around it, each at
  the place, footprint and height the page gives it;
- the page's grid of streets, five lines across and six down, drawn as 19 m carriageways, and the
  street the page paints through its north backdrop; three parks; the river along the south with
  two bridges over it; and 1,474 trees;
- **five rooftop base stations** on the page's five sites, each on a mast 4 m above the roof of the
  core building its site names;
- **200 terminals** where the page starts them — 144 pedestrians, 32 vehicles and 24 fixed cameras —
  each sending its uplink to the base station nearest to it;
- the page's **32 routes**: 24 loops a walker goes around a block on, and 8 loops a car drives.

The venue's frame is the page's: the district's centre is the origin, x runs east and y runs north
(the page writes Z south), in metres. The bounds reach to ±896 m and ±768 m, so that they hold the
backdrop buildings, which stand well outside the core.

The page embeds the place as one JSON document, `riverfront-v1`. `scripts/extract_binjiang_venue.py`
copies it into `venues/data/binjiang_riverfront.json`, and `venues/campus_binjiang.py` builds
everything from that copy; the module never reads the page, because the gateway's image carries the
package and not `docs/`. To make the copy from the page again:

```sh
uv run python scripts/extract_binjiang_venue.py           # write the copy from the page
uv run python scripts/extract_binjiang_venue.py --check   # exit with 1 if the copy differs
```

What the venue contract has no kind for is left out of the park: the sidewalks, the paved lots and
lawns inside the blocks, the paths, the pond, the pitch and the plaza of the parks, the riverside
promenade, and the five facade styles of the buildings.

The vehicles do not follow their routes yet: until the engine's waypoint mobility is bound, a
vehicle whose loop runs east or west where the page starts it drives that way along its street in a
straight line, and one whose loop runs north or south there stands where the page starts it, as the
pedestrians do. Each keeps its route, its phase on it and its speed in its `metadata`, and the way
its loop runs under `direction`.

The park is version `2.0.0` and its scene is `campus-binjiang-riverfront`. The store keeps a version
of a venue, and the name of a scene, for the content it was first stored with, so the park rebuilt
from the page is stored beside the one shipped before it, and a store that holds the earlier one
still starts. The workbench opens the first scene of its library when its address names none, and in
such a store that is the earlier park's scene `campus-binjiang`; until the workbench follows the
`venue` parameter the overview sends, the rebuilt park is chosen by name in the workbench's scene
picker.

## The link parameters of the presets

Each constellation serves in one band, and a copy of it may serve in another. The numbers a
`Service Link` uses in a band are had from `service_link_parameters(constellation, band=...)` in
`constellations.py`, which returns an `NtnLinkParameters` (from `wsim.engine_ref.ntn_channel`) with
the source of every figure, so that a result can say what it used:

| Band | Downlink / uplink | The shadowing and clutter of TR 38.811 | The terminal |
| --- | --- | --- | --- |
| `S` | 2 GHz / 2 GHz | tabulated (Tables 6.6.2-1 to 6.6.2-3) | handheld |
| `Ka` | 20 GHz / 30 GHz | tabulated | VSAT |
| `Ku` | 11 GHz / 14 GHz (an assumption) | interpolated between S and Ka on the logarithm of the frequency | VSAT (an assumption) |
| `L` | 1.5 GHz / 1.6 GHz (an assumption) | extrapolated from S; a figure the line would take below 0 dB is held there and says so | handheld (an assumption) |

`channel_provenance` says which of the three a band is: `tabulated`, `interpolated` or
`extrapolated`, as ADR-0015 requires a result in Ku or L band to say.

The antenna is the set of TR 38.821 that the preset takes it from, and `payload_source` says
whether the report tabulates it for the preset's altitude or the preset assumes it:

- `leo-1200` and `geo` take Set 1 at their own altitudes, which the report tabulates;
- `starlink-gen1`, whose shells stand at 540 to 570 km, takes Set 1 for the orbit at 600 km, the
  nearest tabulated altitude — an assumption, by which ADR-0015 sets the Starlink preset against
  the 600 km cases;
- `meo-10000` takes Set 1 for the geostationary orbit — an assumption, no set being tabulated at
  10,000 km; that aperture makes a cell of 70 km in S band from 10,000 km, where the aperture of a
  low orbit would make one of 770 km;
- in L band and Ku band the aperture the set gives S band is used at the band's frequencies, with
  the beamwidth and the gains that follow from it by TR 38.811 clause 6.4.1, and with the EIRP
  density and the G/T of S band carried over — an assumption, marked `derived` in the source.

Every satellite has 19 beams (`BEAM_COUNT`), as in the evaluation of TR 38.821 and by ADR-0015.
`altitudes_km` lists the altitudes of the shells, each of which makes its own footprint with the
antenna: `payload.beam_diameter_km(altitude_km)`.

What the module computes and how it stands against the figures of 3GPP is in
`docs/design/ntn-link-tier.md`.
