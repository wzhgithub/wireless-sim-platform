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
- A Radio Interface under a measured `ChannelAuthorityMode` must have a trace behind it: a bound
  `LINK_LOSS_OR_SNR` `Collected Data Asset` that covers it, or — for `MEASURED_LOSS_TRACE` alone —
  a binding of one of the two channel tracers the platform ships
  (`plugins_examples.geometry_propagation`, `plugins_examples.sionna_rt_channel`) that traces a
  link to it. A trace a tracer computes is a model's estimate and never a measurement: a run
  whose traced Radio Interfaces are covered by a tracer alone and not by an asset is graded
  `model_assumption`, and its manifest names the tracer.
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
| `starlink-gen1-regenerative@1.0.0` | `build_starlink_gen1_regenerative_constellation` | The shells of `starlink-gen1`, with a `Regenerative Payload` and the grid of `Inter-Satellite Link` s | 4,408 | Ku / Ka |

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

### The access: an uplink the stations grant

The park's access is granted by its stations. Every Radio Interface of the access band mounts the
engine's `mac.ul_grant.v1`: a station divides each slot of 5 ms into 50 `Physical Resource Block`s
and grants them, in turn, to the terminals attached to it that have something to send; a terminal
transmits only with a grant, and asks its station for blocks when a packet is queued. A report of
64 bytes in the most robust modulation is on the air for 0.704 ms, 8 of the 50 blocks of a slot,
so six fit in a slot — 48 of its 50 blocks — and a station can grant its terminals 1,200 packets a
second. The grants of a slot go out one after another, and each is adjudicated at the station like
any other packet. The 24 cameras report at a constant rate, each from its own phase of the period,
so that no station has several reports waiting at one instant.

The five cells share the one 20 MHz block of n78, because a terminal must hear every station to be
handed over from one to another. So two terminals transmitting at once in different cells interfere
at each other's station, and the more a station grants, the more its terminals' packets meet the
packets of other cells. The grids of the five stations are staggered by a millisecond from one
station to the next, so that the grants of a lightly loaded cell do not begin on the same symbols
as the grants of its neighbours; a cell that is full still shares the channel with the rest.

A backhaul joins each station to the core on 5.8 GHz, on a channel of 20 MHz of its own, apart
from the access band: a dish of 30 dBi at the station pointed at the core, and on the core a Radio
Interface for each channel. A backhaul sends one packet in every slot of 0.72 ms — 0.704 ms for the
packet and 16 µs to spare — so a station can hand the core 1,389 packets a second, more than its
access can grant: the access, and not the backhaul, is what a `Load Level` is measured against.
(Before the stations granted the uplink, the five shared one channel in a frame of five slots,
which handed each 250 packets a second.)

### The three Load Levels (Q37)

The park is built at three `Load Level`s, each shipped as a scene of its own, and each terminal's
traffic is scaled by the level's factor. The factors are chosen against the blocks the stations
have. A station grants at most six packets in a slot of 5 ms, 1,200 a second; the busiest of the
five, the station on the central site, is handed about a third of the park's traffic, and the least
busy about a tenth. Measured over ten seconds of a run at each level:

| Level | Scene | Factor | What the stations are granted | Delivered to the core |
| --- | --- | --- | --- | --- |
| within capacity, the default | `campus-binjiang-uplink-grant` | 2 | the busiest station a fifth of its blocks, the others a seventh or less; the terminals' queues stay empty between reports | 99% of the packets |
| at the edge | `campus-binjiang-handover-at-the-edge` | 5 | the busiest station 94 of every 100 of its blocks, the others about half or fewer; its terminals wait a few slots for a grant, and their queues do not grow | 87% |
| over it | `campus-binjiang-handover-over-capacity` | 12 | every station at least 94 of every 100 of its blocks, and the terminals' queues grow for as long as the run lasts | 62% |

The traffic the park was first given — a pedestrian a packet a second, a vehicle three and a
camera four — left the busiest station granted a tenth of its blocks: the park's traffic was very
light, as the owner noted (Q37). Twice that leaves room to spare and still shows a utilisation
that can rise. The edge is where the busiest station's blocks run out; over it, every station's.
The share delivered is of the packets offered by the end of the ten seconds; over it, where the
terminals' queues grow throughout the run, that share falls the longer the run lasts.

### What a run of the park shows (Q38)

For each station, a run of the park reports its `Resource Utilisation` — the blocks it granted
over the blocks of every slot of the run — and its `Carrying Efficiency`: the payload its terminals
sent it that the station handed on to the core and that arrived there, divided by the blocks it
granted, in bytes to a block. A grant carries one packet of 64 bytes on 8 blocks, so the most a
station can carry is 8 bytes to a block. The core, which grants nothing, has no carrying
efficiency. Both are read over
`GET /api/v1/twin/runs/{run_id}/resources`, beside the count of the run's `Cell Handover`s, and
the scene states its level in its scenario's `load_level`.

Because the cells share one channel, the utilisation rises with the load and the carrying
efficiency falls. Over the same ten seconds: within capacity each station carries 6.6 to 7.5 bytes
to a block and one packet in ten is sent again; at the edge the busiest station carries 2.9 bytes
to a block and the others up to 5.0; over it, the busiest carries under one and the others no more
than 3.5. The utilisation says how much of the resource was taken; the carrying efficiency says how much
of what was taken carried a packet through — the two questions Q38 keeps apart. Terminals that
turned their power down near their station, as a real network's do, would interfere less with the
cells around them; the engine has no such control yet, and the park's cells are as they stand.

The park is version `2.0.0`, and its three scenes are `campus-binjiang-uplink-grant`,
`campus-binjiang-handover-at-the-edge` and `campus-binjiang-handover-over-capacity`. The store
keeps a version of a venue, and the name of a scene, for the content it was first stored with, so
a scene of the park that changes has been shipped under a name of its own, named for what happens
in it: the park rebuilt from the page, its terminals standing still, is
`campus-binjiang-riverfront`; the park that moves and hands its terminals over, as it was before
its stations granted the uplink, is `campus-binjiang-handover`; and the park whose stations grant
the uplink is `campus-binjiang-uplink-grant`, stored beside the other two in a store seeded before
they did. (The park shipped before the rebuild is `campus-binjiang`.) The scene within capacity is
named for the uplink the stations grant, as its identifier is, so that the scene picker of a store
holding the moving park as well tells the two apart. The two scenes at the edge and over capacity
were first shipped with the uplink granted, and keep their names. Where a store already holds
another scene under the name of one the platform ships — a user's, say — the gateway keeps the
scene that is there, writes which scene it could not store under that name and whose scene stands
in its place, and starts all the same.
The workbench opens the first scene of its library when its address names none, and in a store
that holds the earlier park's scene `campus-binjiang` that is the one it opens; until the
workbench follows the `venue` parameter the overview sends, the park whose stations grant the
uplink is chosen by name in the workbench's scene picker, among its three levels.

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
the same scene under the other turn. Both carry the central building's blockage into the run by a
channel trace that the built-in ray caster casts along the walk; what the engine reaches of the
page's conclusions, and what it does not, is written under *What the engine reaches of the page's
conclusions*.

Three things of the page are kept as they are, by decision. The page's six cars, twelve lamps and
eight benches are kept as data in `venues/campus_walk.py` (`CARS`, `LAMPS`, `BENCHES`), in the
venue's frame, and are not drawn: the venue contract has no scenery kind for them, and the
contract is not opened for this. The two turns of the scene — alike, and pedestrian first — are
made with fixed slot tables in the bundle's profiles, not by a scheduler that divides a slot among
terminals, as the bundle's header says. And the scene the console opens for the venue, the one
`build_campus_walk_bundle` ships to the Digital Twin, still runs the walk under the page's law of
distance alone: it is the two examples under `scenarios_examples/` that bind the ray caster.

### The park under a satellite

The park's stations keep granting its uplink when a satellite is added to its scenario (ADR-0015).
Nothing of the park is changed to make room for one: a scenario takes the park as it ships and adds
beside it a terminal, a satellite and a `Feeder Station`. The scenario then names a `Constellation`,
and every link carries its delay of propagation, the park's included, so that a grant a terminal
sends is judged at its station when it arrives. At the scale of the park that delay is a few
microseconds against a slot of 5 ms: over the same two seconds the park delivers the same packets to
the core, flow for flow, and each station grants the same blocks as on the ground. What changes is
the time on every record, which is the arrival of its signal. A run takes longer, since every
transmission now has an arrival of its own: on the machine the two lines were joined on, two seconds
of the park took 2.6 s of wall time on the ground and 13 s under a satellite, and six seconds 7.5 s
and 34 s, the three `Cell Handover`s of the six falling where they fall on the ground. This is held
by `tests/test_satellite/test_the_park_under_a_satellite.py`.

### The laboratory's walks (Q36)

The laboratory ships three walks, Test 1, Test 2 and Test 3, in the layout of measured walks. No
measurement campaign has been connected yet, so they are **synthetic reference data**, made by
`venues/lab_studio.py` from the venue's own geometry in the place of a campaign's export. Each says
so three ways: in its `name` (合成参考数据), in its `method`, which names what made it where a
recorded walk's is left empty, and in its `source_note`. A calibration reads the `method` and says
that what it was fitted to is not a measurement. A venue that ships no walk at all has no
calibration, and says so when asked for one.

A field is calibrated against every walk its venue ships — all but the last fitted on, the last
held out — by `POST /api/v1/twin/coverage/calibration`. Its answer gives the error before any
calibration and the error after it, both on the readings held out, as the `Hold-out Error`, beside
the error on the readings the line was fitted on. The same field is had with the calibration
applied, or without it, from `POST /api/v1/twin/coverage?calibrated=true` or without the
parameter; once the calibration has been made, switching it on and off fits nothing again. What
is answered with the calibration on is the calibration against every walk, whatever fit of one
named walk was made in between. The fit of one named walk,
`POST /api/v1/twin/coverage/bias-regression`, holds out the last third of that walk by the order
its readings were taken. In both requests the field must be the venue's own: the walks of one
venue are not fitted to a field of another, and such a request is not found. A venue whose walks
say nothing at a field's grid — none of their readings lies on it — is not calibrated for that
field: a fit against it names no corrected field, and asking for the field calibrated is refused.
The origin of every field of the answers of the twin's analyses — a coverage field, the difference
of two, a fit, a station recommendation, runs side by side, what a run's stations were granted and
why a metric moved — is in the field dictionary, `GET /api/v1/twin/data-dictionary`, in the words
of the glossary's `Data Origin`; the answer of a calibration carries the origin of the field and
of what it was fitted to in its own `field_origin` and `measurement_origin`.

Because a venue is stored under a version for the content it was first stored with, the
laboratory with its walks marked is version `1.1.0`. A store seeded before keeps `1.0.0`, whose
walks are named as measured walks were and say nothing of what made them — their `method` is
empty, as a recorded walk's is. The store keeps the name of a scene the same way, so the
laboratory's scene, which names its venue by version, has shipped under a name of its own since
its walks were marked: `lab-studio-patrol-marked-walks`, beside `lab-studio-patrol` in a store
seeded before. The gateway starts on such a store, seeds `1.1.0` and the scene that names it
beside the earlier version and the earlier scene, and refuses nothing: the earlier scene is kept
as it is.

A coverage field asked of no scene in particular is computed for the scene of the venue that
names its newest version — `lab-studio-patrol-marked-walks` on either store — and its
calibration, by `POST /api/v1/twin/coverage?calibrated=true` or by
`POST /api/v1/twin/coverage/calibration`, is answered as made on synthetic reference data. The
kept scene `lab-studio-patrol` still names `1.0.0`: named in a request (`?bundle_id=`), it opens
the laboratory as that build shipped it, and a calibration asked of `venue_version` `1.0.0`, or
by `asset_version` in `POST /api/v1/twin/coverage/bias-regression`, is fitted to the earlier
version's walks and answered as `recorded`, since nothing marks those. That is not so: the
readings are the same program-made ones as `1.1.0` ships, under another label. The marked walks
are had by naming `1.1.0`, or the scene that names it.

### The vocabularies the console offers

`venues/terminology.py` builds the five vocabularies the gateway seeds (`TerminologyProfile`s):
the platform's own words, 平台规范, as `GLOSSARY.md` names each of the forty terms, and the four
alias packs of the design's terminology table — 滨江科创园, 实验室工作台, 课题四 / 3GPP and
高速异构 — in which a subject's own words stand for each term. A word the design's table filed
under a term whose thing it does not name is left out, as the record's correction 3 found them: a
blockage by a building and a propagation path are not a `Logical Link`, SINR and a propagation
loss are not the received power, a serving cell is not a `Cell Handover`, and the name of one term
is never filed under another. So is every name `GLOSSARY.md` says to avoid, in English (`gNB`,
`UE`) and in Chinese (the bare 资源块 and 吞吐量, a heatmap, 传播场, 负载). Where a subject's every
word for a term was left out, the vocabulary carries the platform's own name for it, as it does
where the table leaves a cell empty.

The console keeps a copy of each pack of its own, to label things with before the gateway
answers (`web/src/twin/terminology/builtinProfiles.ts`), and of two vocabularies offered under
one id it shows the one with the greater version. The builder and the console's copy of each
alias pack therefore say the same words at the same version, `1.1.0`, and
`tests/test_twin_store/test_terminology.py` holds them to each other. A store seeded before the
correction keeps `1.0.0`, whose words are the table's as it was first read; the gateway starts on
such a store, seeds `1.1.0` beside it, and the console shows the newer.

## What the engine reaches of the page's conclusions, and what it does not

The page's model is small and written down in full: a path loss of `43 + 30·log10(d)` dB with 16 dB
more behind the building; slots of 1 ms of 50 Physical Resource Blocks; packets of 100 bytes; two
turns of the uplink, alike and pedestrian first. Its conclusions, which the engine is to reach under
the same simplified settings, are four: Pedestrian A's uplink rate falls while the building stands
between A and the station and recovers once the walk has passed it; Terminal B's rate does not change
meanwhile; under the turn that favours the pedestrian A's rate is higher than under the other while
the building blocks; and packets are conserved.

**How far this is done.** All four are reached. The first two are reached *in one run of the
walk*: the two examples under `scenarios_examples/` bind the built-in ray caster, which casts a
channel trace along the walk — a ray for each link at every sample time, from where the pedestrian
then stands — and in each of them A's uplink rate falls while A is behind the building and is
itself again past it. All four are held at the three stations of the walk, where the pedestrian
stands still, by `tests/test_engine_ref_twin/test_campus_walk_stations.py`; the first two in one
run are held by `tests/test_engine_ref_twin/test_campus_walk_blockage.py`.

**What one run shows.** The examples run the page's scene for 60 s with the trace sampled every
100 ms. A is behind the building from 15 s to 35 s of its walk, and the rates of its uplink, in
packets a second, are:

| Stretch of the walk | Turn alike | Turn pedestrian first |
| --- | --- | --- |
| before the building, 0 to 15 s | 250 | 300 |
| behind the building, 15 to 35 s | 122 | 146 |
| past the building, 35 to 60 s | 250 | 300 |

Terminal B's uplink delivers 250 packets a second under the alike turn and 200 under the other
over the whole run. The alike turn delivers 36,374 of its 42,000 packets, where the scene without
the blockage delivers 39,000; the pedestrian-first turn 35,844, against 38,999. The packets that
are not delivered are nearly all waiting in a queue at the end, not lost: a packet that fails
behind the building is sent again, and every attempt takes a slot of the terminal's turn.
`scenarios_examples/README.md` gives the account packet by packet.

**What approaches the page.**

- *The loss of the link.* The page's law is a log-distance law of exponent 3 from one metre. The
  channel trace the ray caster casts uses the free-space loss at one metre at the carrier, 43.3 dB
  at 3.5 GHz, in place of the page's 43 dB: a third of a decibel, and the whole of the difference
  between the two laws.
- *The blockage.* Behind the building the page charges 16 dB more. The venue's central building
  carries that as its attenuation, and the ray caster charges the cheaper of going through it and of
  the knife-edge loss over its roof, which is more than 16 dB for a station 15 m up and a terminal
  1.5 m up: so the trace carries the page's 16 dB, and A's signal-to-noise ratio behind the
  building is 16 dB below what the same spot gives without it: 27.6 dB before the building, 12.0 dB
  behind it.
- *Where the building blocks.* The caster finds the building on the same stretch of the walk as the
  page does, from x = −16 to x = 16. The trace is sampled every 100 ms and the engine holds each
  sample until the next, and at the two instants x = ±16 the ray only grazes the building's edge,
  which the page counts and the caster does not: so the engine's blockage runs from 15.1 s to
  35.0 s of the walk, where the page's runs from 15 s to 35 s — a tenth of a second short at the
  start.
- *The turns.* The page's alike turn gives each terminal two and a half of the five groups of an
  uplink slot. Its pedestrian-first turn goes A, A, B, so A has two groups to B's one while both
  have packets waiting; a terminal with nothing to send passes its group on, so by the page's own
  count over its run A has 3.31 of the five and B 1.69, 66 to 34. The bundle's alike turn gives each
  terminal five of ten uplink slots, the page's 50 to 50, and its pedestrian-first turn six and
  four, 60 to 40.
- *The conclusions, at the three stations.* A's uplink rate falls to half while the building blocks
  and is itself again past it; B's rate is the same at every station; under the pedestrian-first
  turn A's rate behind the building is a fifth higher than under the alike turn, and B's is lower;
  every packet is delivered, lost after its last attempt or waiting at the end; and a run made twice
  gives the same results.

**What cannot approach the page, and why.**

- *The absolute rates.* The page sends up to four packets of 100 bytes per group of ten blocks,
  twenty a slot. The engine's `mac.tdma.v1` sends one packet a turn, and every packet carries a
  header of 24 bytes at the base rate; the scene's turns therefore carry 250 packets a second each,
  where the page carries about 4,000. The scene keeps the page's *load* rather than its counts: A
  asks for a fifth more than its alike turn carries and B for exactly its turn, as each does of the
  page's turn.
- *The signal-to-noise ratios.* The page's uplink ratio is `116 − L`, a constant of its own; the
  engine's is the terminal's transmit power, the station's antenna gain and the thermal noise over
  the band, 23 dBm, about 9.6 dBi and −96 dBm. The *difference* between a clear and a blocked link is
  the page's 16 dB; the levels are the engine's.
- *The steps of the rate.* The page sorts each slot's ratio into four tiers and lets a terminal send
  four, two, one or no packets a group, failing 3, 9 or 22 per cent of the time. The engine has no
  link adaptation: a flow keeps one modulation and one packet size, and its rate falls through
  failures — the built-in error curve of MCS 2, twelve decibels wide, gives a blocked link a packet
  error rate of one half. So the engine's blocked rate is half its clear one, where the page's is a
  fifth.
- *The scene the console opens.* The scene `build_campus_walk_bundle` ships to the Digital Twin runs
  the walk under the page's law of distance alone, without the trace; the blockage is in the two
  examples under `scenarios_examples/`. To carry it into the console's scene too is a change to
  that bundle, which is the Digital Twin's and was not made here.

The engine's numbers at the three stations, in packets a second, each run of two and a half seconds:

| Station of the walk | Turn | A's uplink | B's uplink | A's ratio, uplink |
| --- | --- | --- | --- | --- |
| before the building (x = −20) | alike | 250 | 250 | 27.6 dB, no errors |
| behind the building (x = 3) | alike | 122 | 250 | 12.0 dB, half fail |
| past the building (x = 30) | alike | 250 | 250 | 27.1 dB, no errors |
| before the building | pedestrian first | 300 | 200 | 27.6 dB, no errors |
| behind the building | pedestrian first | 144 | 200 | 12.0 dB, half fail |
| past the building | pedestrian first | 300 | 200 | 27.1 dB, no errors |

The page has A behind the building from 15 s to 35 s of its 50 s walk, from x = −16 to x = 16: the
ray from its antenna meets the building's near face at three eighths of A's x. The shipped scene's
readings are taken at 27 s, in the middle of that stretch, and at 45 s.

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
