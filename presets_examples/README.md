# Official Scenario Preset bundles

Reusable, versioned `ScenarioPreset` bundles. Each file is one bundle; reference it from a
`ScenarioSpec` through `preset_refs`, and register the file through `wsim --preset` (or
`store.register_preset`) before compiling.

| Bundle | File | Demonstrates |
| --- | --- | --- |
| `wsim.tdma-backbone@1.0.0` | `tdma_backbone.yaml` | TDMA terminals / relay / gateway under `PHYSICAL_MODEL`, a `sensing → spectrum_control` loop joined by a `Control Blackboard` topic, and a default analyzer |
| `wsim.measured-link-replay@1.0.0` | `measured_link_replay.yaml` | A `MEASURED_LOSS_TRACE` terminal profile for replaying a measured link, with a default analyzer |
| `wsim.red-blue-jamming@1.0.0` | `red_blue_jamming.json` | Blue terminal and Red jammer controllers writing the same knob on disjoint scopes, the Red one on a `jamming_decision` windowed event |
| `wsim.campus-walk@1.0.0` | `campus_walk.yaml` | The network of the reference page 课题四 in the venue 步行园区: one base station, a walking pedestrian and a fixed terminal, with the uplink shared by two turns of a TDMA frame — alike, or pedestrian first — and a default analyzer |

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

## The places the Digital Twin ships

`venues/` builds the `Twin Venue` documents the Digital Twin opens with — 滨江科创园, 小园区, 步行园区,
实验室 and 厂房 — the scenes made in them, and the high-speed corridor's venue. Each is plain code, so the
platform ships the same documents on every host. 小园区, 实验室 and 厂房 are built by the modules
beside the park's (`campus_small.py`, `lab_studio.py`, `factory_demo.py`), each with its scene, and
步行园区 by `campus_walk.py`, described at the end of this page.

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

**步行园区** is the campus of the reference page
[`课题四_三维园区行人与虚拟终端业务孪生.html`](../docs/reference/twin-console/课题四_三维园区行人与虚拟终端业务孪生.html),
laid out as the page's own code lays it out (the record's Q25: the page's scene is the engine's
reference case). The page embeds no venue document, so `venues/campus_walk.py` copies its literals
and replays its generator; the tests hold every one of them to the page — its 13 campus buildings,
the central building that occludes (12 m by 18 m and 12 m high, costing a wave 16 dB), the ring of
30 buildings around them, its 118 trees, its five roads and its ground of grass, the station's mast
at the origin and Pedestrian A's 80 m walk at 1.6 m/s. The venue contract has no kind for a car, a
lamp or a bench, so the page's six cars, twelve lamps and eight benches are kept as data in the
module, in the venue's frame, until it has one.

The venue's frame is the page's with the depth turned round: x is the page's coordinate along its
street, and y is the negative of its depth, as for the park. The station's mast is (0, 0); its
antenna, 15 m up the mast, is where the page's `tower` stands.

The page's network is the **`wsim.campus-walk`** bundle: the station on the mast, Pedestrian A
(who walks the route with the engine's waypoint mobility, a terminal 1.5 m above the ground) and
Terminal B, which stands still where the page's `still` terminal does. `scenarios_examples/campus_walk.yaml`
is the scene the platform ships for the venue, and `scenarios_examples/campus_walk_pedestrian_first.yaml`
the same scene under the other turn. Both run under the page's law of distance alone; what that
leaves of the page's scene is written under *What the engine reaches of the page's conclusions*.

## What the engine reaches of the page's conclusions, and what it does not

The page's model is small and written down in full: a path loss of `43 + 30·log10(d)` dB with 16 dB
more behind the building; slots of 1 ms of 50 Physical Resource Blocks; packets of 100 bytes; two
turns of the uplink, alike and pedestrian first. Its conclusions, which the engine is to reach under
the same simplified settings, are four: Pedestrian A's uplink rate falls while the building stands
between A and the station and recovers once the walk has passed it; Terminal B's rate does not change
meanwhile; under the turn that favours the pedestrian A's rate is higher than under the other while
the building blocks; and packets are conserved. `tests/test_engine_ref_twin/test_campus_walk_stations.py`
holds the engine to all four, at the three stations of the walk where the trace can be cast (below).

**How far this is done.** The venue, the bundle and the check of all four conclusions at the three
stations are done. What is not done is the first conclusion *in one run of the walk*: neither
example under `scenarios_examples/` carries the blockage, so a person who runs them does not see A's
uplink rate fall. In the shipped scene A's uplink delivers 250 packets a second in every five seconds
of the run, and A's uplink ratio is 28.3 dB from 20 s to 30 s — where the page has A behind the
building — against 27.0 dB in the first five seconds. It is highest where the page's is lowest,
because there A is nearest the station. The two things that stand in the way are the last point
under *What cannot approach the page* below, and the second of them is the owner's to decide.

**What approaches the page.**

- *The loss of the link.* The page's law is a log-distance law of exponent 3 from one metre, and the
  scene gives the engine's propagation exactly that (`prop.log_distance.v1`, `reference_loss_db: 43`).
  The channel trace the geometry plugin casts uses the free-space loss at one metre at the carrier,
  43.3 dB at 3.5 GHz, in place of the page's 43 dB: a third of a decibel.
- *The blockage.* Behind the building the page charges 16 dB more. The venue's central building
  carries that as its attenuation, and the ray caster charges the cheaper of going through it and of
  the knife-edge loss over its roof, which is more than 16 dB for a station 15 m up and a terminal
  1.5 m up: so the trace carries the page's 16 dB, and A's signal-to-noise ratio behind the building is
  16 dB below what the same spot gives without it: 27.6 dB before the building, 12.0 dB behind it.
  The caster finds the building on the same stretch of the walk as the page does, from x = −16 to
  x = 16.
- *The turns.* The page's alike turn gives each terminal two and a half of the five groups of an
  uplink slot. Its pedestrian-first turn goes A, A, B, so A has two groups to B's one while both have
  packets waiting; a terminal with nothing to send passes its group on, so by the page's own count
  over its run A has 3.31 of the five and B 1.69, 66 to 34. The bundle's alike turn gives each
  terminal five of ten uplink slots, the page's 50 to 50, and its pedestrian-first turn six and four,
  60 to 40.
- *The conclusions, at the three stations.* A's uplink rate falls to half while the building blocks
  and is itself again past it; B's rate is the same at every station; under the pedestrian-first turn
  A's rate behind the building is a fifth higher than under the alike turn, and B's is lower; every
  packet is delivered, lost after its last attempt or waiting at the end; and a run made twice gives
  the same results.

**What cannot approach the page, and why.**

- *The absolute rates.* The page sends up to four packets of 100 bytes per group of ten blocks, twenty
  a slot. The engine's `mac.tdma.v1` sends one packet a turn, and every packet carries a header of 24
  bytes at the base rate; the scene's turns therefore carry 250 packets a second each, where the page
  carries about 4,000. The scene keeps the page's *load* rather than its counts: A asks for a fifth more
  than its alike turn carries and B for exactly its turn, as each does of the page's turn.
- *The signal-to-noise ratios.* The page's uplink ratio is `116 − L`, a constant of its own; the
  engine's is the terminal's transmit power, the station's antenna gain and the thermal noise over the
  band, 23 dBm, about 9.6 dBi and −96 dBm. The *difference* between a clear and a blocked link is the
  page's 16 dB; the levels are the engine's.
- *The steps of the rate.* The page sorts each slot's ratio into four tiers and lets a terminal send
  four, two, one or no packets a group, failing 3, 9 or 22 per cent of the time. The engine has no link
  adaptation: a flow keeps one modulation and one packet size, and its rate falls through failures —
  the built-in error curve of MCS 2, twelve decibels wide, gives a blocked link a packet error rate of
  one half. So the engine's blocked rate is half its clear one, where the page's is a fifth.
- *The walk with the blockage, in one run.* The engine's own propagation has no blockage in it, and a
  building's cost reaches it only as a channel trace made before the run. Two things keep such a
  trace out of the examples. First, the trace the platform makes today
  (`plugins_examples.geometry_propagation`) casts one ray per link, at fixed ends, and writes the same
  loss at every sample time, so it cannot follow a terminal that walks: a traced walk needs
  `GeometryPropagationMaterializer` to take a position at every sample time, along a route. Second, a
  traced Radio Interface must take the whole loss from the trace — its environment must be
  passthrough, which keeps the engine's own propagation out of such a run — and the compiler
  (`wsim/compiler/semantics.py`) requires every traced Radio Interface to be covered by a bound
  `LINK_LOSS_OR_SNR` `Collected Data Asset`, which the glossary defines as data derived from
  real-world measurements. A scene traced from the venue's geometry has none: either the compiler
  must accept the binding of a geometry plugin as that coverage, or a site record must be registered
  as such an asset, and which of the two is the owner's decision. Until then the examples run the walk
  under the page's law of distance alone, and the blockage is checked with the pedestrian standing
  before the building, behind it and past it, each under both turns.

The engine's numbers at the three stations, in packets a second, each run of two and a half seconds:

| Station of the walk | Turn | A's uplink | B's uplink | A's ratio, uplink |
| --- | --- | --- | --- | --- |
| before the building (x = −20) | alike | 250 | 250 | 27.6 dB, no errors |
| behind the building (x = 3) | alike | 122 | 250 | 12.0 dB, half fail |
| past the building (x = 30) | alike | 250 | 250 | 27.1 dB, no errors |
| before the building | pedestrian first | 300 | 200 | 27.6 dB, no errors |
| behind the building | pedestrian first | 144 | 200 | 12.0 dB, half fail |
| past the building | pedestrian first | 300 | 200 | 27.1 dB, no errors |

The page has A behind the building from 15 s to 35 s of its 50 s walk, from x = −16 to x = 16: the ray
from its antenna meets the building's near face at three eighths of A's x. The shipped scene's
readings are taken at 27 s, in the middle of that stretch, and at 45 s.
