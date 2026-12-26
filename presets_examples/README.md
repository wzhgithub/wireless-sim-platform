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
  core building its site names, and a **core gateway** on the roof of the central site, under the
  mast of its station, to which every station hands what it receives;
- **200 terminals** where the page starts them — 144 pedestrians, 32 vehicles and 24 fixed cameras —
  walking the page's loops, driving its rings or standing at their posts, each sending its uplink
  to the core through one of the five stations;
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

The pedestrians and the vehicles follow the page's routes. A pedestrian walks the loop the page
starts it on and a vehicle drives its ring, from its own place on its route at the page's speed for
it, by the engine's waypoint mobility (`mob.waypoints.v1`): each mover's `Node Profile` holds the
corners of its loop as offsets from where the page starts it, so it goes round the loop and comes
back to where it began. Its route, its phase on it and its speed stay in its `metadata`.

Which station serves a terminal is decided while the run lasts, as the owner asked (Q24). A camera
is linked to the base station nearest to it. A pedestrian or a vehicle is linked to all five
stations, the one nearest to where the page starts it named first, since the engine takes the first
of a terminal's `Logical Link`s as its `Serving Base Station` when the run begins. From there the
engine's A3 policy (`plugins_examples/handover_a3.py`), bound over every terminal of the park and
asked every 200 ms, hands a terminal to the neighbouring station it hears 3 dB stronger than its
serving station for 1 s — the reference page's own thresholds. The `Interference Coupling` of a
terminal is built from the band and the received power and never from its links (ADR-0004), so the
station a terminal is handed to is coupled with it already. A sixty-second run of the park hands
over 55 times, 45 of them vehicles and 10 pedestrians, all by Event A3.

Every terminal's traffic ends at the core, so a packet reaches the core through whichever station
serves its sender when it is sent, before a handover and after it. The stations are `RELAY` nodes
that carry the cells and forward to the core, and the core is the park's one `GATEWAY`. That shape
is a decision taken, and not a change to the engine: the engine forwards a packet that reaches a
gateway other than the one its flow names only over a path between the two, and no `Logical Link`
joins the park's stations. With five gateways and no core, as the park had before, every packet a
terminal sent after a handover arrived at the station it was handed to and was recorded `NO_ROUTE`
there. The other way — five gateways, and an engine that routes between them — is a change to the
engine, and has not been taken.

A backhaul joins each station to the core on 5.8 GHz, 40 MHz, apart from the access band: a dish
of 30 dBi at the station pointed at the core, and a frame of five slots of 0.8 ms, one for each
station, so that the stations hand packets to the core one at a time. Each station can hand the
core 250 packets a second; the busiest is handed 107 a second over a sixty-second run. A
terminal's own transmit slot in the access frame caps what it can send at five packets a second. A
traffic level that offered a station more than 250 packets a second would wait at the backhaul;
that is a limit of this backhaul and not of the park's access.

The reference page lists five stations and no core. In the twin's playback the core is listed with
the five stations, as a sixth `Base Station` with no terminal attached to it, since it is a
`GATEWAY`: its uplink throughput is the whole park's. That listing follows from the decision above.
The console is to draw a `GATEWAY` that no terminal is linked to differently from the five
stations, so that the core does not pass for a sixth station of the park as the reference page
lists them; that is a task of the line of work that owns the console, and the listing here does
not wait for it.

The park's stations still show no resource utilisation, so they carry no carrying efficiency and
the park has no load levels. A park run answers `0` blocks granted and `0` blocks available for
every station on `GET /api/v1/twin/runs/{run_id}/resources`, and three load levels of its traffic
would not change that, because the park's access is not scheduled in blocks: every Radio Interface
of the park has one transmit slot in each frame of 200 ms and sends in it. The engine's
`mac.prb_ofdma.v1` schedules the queue of the interface that mounts it — a base station's
downlink, or a terminal's own uplink, in blocks that are then the terminal's own — and nothing in
the engine lets a base station divide the blocks of its cell among the uplinks of the terminals it
serves. The reference page relies on exactly that: it counts a site's utilisation as the blocks
its terminals demand over the blocks the site has, capped at all of them. The platform counts the
blocks granted instead (Q38), and the two agree where a station grants its blocks on demand. The
park's three `Load Level` s — within capacity, at the edge and over it, the default within
capacity (Q37) — therefore wait on a decision that is not the park's to take: whether the engine
is to schedule the uplink of a cell from its station. With that decision come the factors of the
levels, chosen against the blocks a station has, and what a station's payload is to count for its
carrying efficiency, which today is what the station itself sent and what arrived — for a station
of the park, what it handed to the core — and never what the terminals sent it.

The park is version `2.0.0`, and the scene of the park whose terminals move and are handed over is
`campus-binjiang-handover`. The store keeps a version of a venue, and the name of a scene, for the
content it was first stored with, so a scene of the park that changes is shipped under a name of
its own: the park rebuilt from the page, its terminals standing still, is
`campus-binjiang-riverfront`, and the park that moves is stored beside it in a store seeded before
its terminals moved. (The park shipped before the rebuild is `campus-binjiang`.) Where a store
already holds another scene under the name of one the platform ships, the gateway keeps the scene
that is there, writes which scene it could not store under that name and whose scene stands in its
place — the platform's own, as an earlier build shipped it, or a user's — and starts all the same.
The workbench opens the first scene of its library when its address names none, and in a store
that holds the earlier park's scene `campus-binjiang` that is the one it opens; until the
workbench follows the `venue` parameter the overview sends, the park that moves is chosen by name
in the workbench's scene picker.
