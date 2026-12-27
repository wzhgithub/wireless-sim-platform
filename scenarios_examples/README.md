# Example scenarios

Ready-to-run `ScenarioSpec` and `ExperimentSpec` documents for the `wsim` command line. Every
document in this directory is loaded, validated and run by
`tests/test_gateway_and_cli/test_examples.py`, by the commands given here, so an example cannot
silently stop working.

| Document | Kind | Shows |
| --- | --- | --- |
| `plain_link.yaml` | `ScenarioSpec` | A point-to-point TDMA link under `PHYSICAL_MODEL`: two terminals 60 m apart, one constant-bit-rate flow, 0.5 s |
| `tdma_backbone.yaml` | `ScenarioSpec` | The `wsim.tdma-backbone` preset bundle: two terminals, a relay and a gateway, the bundle's `sensing → spectrum_control` power loop, and two flows crossing the relay in opposite directions |
| `red_blue_jamming.yaml` | `ScenarioSpec` | The `wsim.red-blue-jamming` preset bundle: two blue terminals with a flow between them and a red pulsed jammer, whose `jam.reactive` controller stands by until a blue reception is adjudicated |
| `plain_link_sweep.json` | `ExperimentSpec` | The same scenario swept over the path-loss exponent (2.5, 3.0, 3.5) |
| `measured_link_replay.yaml` | `ScenarioSpec` | A point-to-point link replayed from an ingested measured loss trace (`MEASURED_LOSS_TRACE`): the trace, not a propagation model, is the only loss authority |
| `campus_walk.yaml` | `ScenarioSpec` | The `wsim.campus-walk` preset bundle under the turn that treats the terminals alike: the scene of the reference page 课题四 in the venue 步行园区 — one base station, Pedestrian A walking 80 m walking 80 m and Terminal B standing still, each sending uplink — for 60 s, with the page's law of distance and the central building's 16 dB of blockage carried to the engine by a channel trace the built-in ray caster casts along the walk |
| `campus_walk_pedestrian_first.yaml` | `ScenarioSpec` | The same scene on the same bundle under the turn that favours the pedestrian: three uplink slots of every five go to A and two to B |
| `leo_single_pass.yaml` | `ScenarioSpec` | The first validation experiment of the satellite line (ADR-0015): one terminal at the park and one pass of a satellite of the Starlink shell at 550 km, under the `starlink-gen1` constellation; no traffic, and the curves of the pass in the run's event trace |
| `leo_bent_pipe.yaml` | `ScenarioSpec` | A packet judged over a `Transparent Payload`: a terminal and a gateway at the park joined through one satellite of Starlink by its `Service Link` and its `Feeder Link`, under the channel of TR 38.811 (`prop.ntn_38_811.v1`), with the delay of both legs in every record |

Raw exports and Binding Maps that an example needs are kept under `data/`: the loss trace of
`measured_link_replay.yaml` and its Binding Map are `data/measured_loss_trace.csv` and
`data/measured_loss_trace_binding.yaml`.

## Running an example

Run the commands from the repository root. Every run is archived in the authoritative store, so
name a store outside the repository: without `WSIM_STORE_ROOT` or `--store-root` the command writes
a `wsim-store/` directory into the current one. A scenario that references a preset bundle —
`tdma_backbone.yaml` and `red_blue_jamming.yaml` — is run with that bundle registered through
`--preset`; the plugins the bundles name (`spectrum.sensing`, `spectrum.power_control`,
`jam.reactive`, `analyzer.delivery_stats`) are served by the platform's default registry. The two
campus walk examples take the same bundle, `presets_examples/campus_walk.yaml`, and bind one more
plugin, the built-in ray caster `plugins_examples.geometry_propagation`, which the registry serves too.

```sh
export WSIM_STORE_ROOT="$HOME/wsim-store"

uv run wsim validate scenarios_examples/plain_link.yaml    # compile the scenario, run nothing
uv run wsim run scenarios_examples/plain_link.yaml         # compile and run it on this host
uv run wsim run scenarios_examples/tdma_backbone.yaml \
    --preset presets_examples/tdma_backbone.yaml           # a bundle scenario, with its bundle
uv run wsim run scenarios_examples/red_blue_jamming.yaml \
    --preset presets_examples/red_blue_jamming.json
uv run wsim experiment scenarios_examples/plain_link_sweep.json   # run the whole sweep
uv run wsim run scenarios_examples/campus_walk.yaml \
    --preset presets_examples/campus_walk.yaml            # the reference page's scene, for 60 s
uv run wsim run scenarios_examples/campus_walk_pedestrian_first.yaml \
    --preset presets_examples/campus_walk.yaml            # the same, pedestrian first
uv run wsim run scenarios_examples/leo_single_pass.yaml     # a satellite's pass over the park
```

`plain_link.yaml` delivers 5 of its 5 packets, with a mean SINR of 22.6 dB. `tdma_backbone.yaml`
delivers 10 of its 10 packets, and its power loop steps the terminals' transmit powers down at
each decision instant where a change is still needed;
`red_blue_jamming.yaml` delivers 3 of its 5 packets: the first ones get through while the red
jammer stands by, and once a blue reception has been adjudicated the jammer's pulses keep the rest
from arriving. The same document and the same seed always give the same run id and the same
results; `--seed <n>` runs another seed.

## A store kept from an earlier build

The two channel tracers — the built-in ray caster `plugins_examples.geometry_propagation` and the
Sionna RT adapter `plugins_examples.sionna_rt_channel` — changed in this build: a traced link may
name the mobility of an end that moves (`src_mobility`, `dst_mobility`), which is how the walking
campus is traced along its walk. Their manifests changed with their parameters, so they took a
version of their own: both are `1.1.0` now, where a build before this one shipped them at `1.0.0`
(`plugins_examples/README.md` says why). A store keeps one manifest to a `(plugin_id, version)`
and refuses to overwrite it, and the command line registers every official plugin's manifest at
the start of every compile; the two no longer meet, so a store seeded by an earlier build — a
deployment's data volume kept across the update, say — keeps working, and nothing has to be
dropped:

- A scenario that binds no tracer, as `plain_link.yaml`, compiles on it as on a fresh store.
- A scenario written before that binds a tracer by a range, as `plugin_version: ^1.0.0`, compiles:
  the range resolves to the newest version the registry offers inside it, here `1.1.0`, and the
  plan carries that version.
- A scenario that names `1.0.0` exactly is answered as the platform answers a version it no longer
  serves — not found, with the version it does serve — and never as a fault of the store:

  ```
  invalid: RESOURCE_NOT_FOUND: unresolved plugin 'plugins_examples.geometry_propagation@1.0.0'; this host serves 1.1.0 of it
  ```

  Such a scenario names `1.1.0`, or the range, to compile again.

What the store held from the earlier build stays in it under `1.0.0`, beside what this build
registers; a run recorded before the update is still a record. `tests/test_gateway_and_cli/test_campus_walk.py`
seeds a store with the manifests of `1.0.0` as that build wrote them and holds all three points.

## The scene of the reference page 课题四

`campus_walk.yaml` is the scene the platform ships for the venue 步行园区, and
`campus_walk_pedestrian_first.yaml` the same scene under the other turn of the uplink. Each sends
42,000 packets in its 60 s — the page's 50 s walk and ten seconds in which Pedestrian A stands still
— and delivers 36,374 under the alike turn, 35,844 under the other. Both runs carry the central
building's blockage, so in both of them A's uplink rate falls while the building stands between A
and the station and recovers once the walk has passed it, which is the first conclusion of the
page.

**How the blockage reaches the engine.** The engine's own propagation has no blockage in it. A
building's cost reaches it only as a channel trace made before the run, and a trace follows a
walking terminal because the built-in ray caster
(`plugins_examples.geometry_propagation`) casts a ray for each link at every sample time of the
run — here every 100 ms, the page's statistics window — from where each end stands at that
instant. The pedestrian's place comes from the route and the speed of the bundle's profile, as
`mob.waypoints.v1` names them, computed by the engine's own waypoint mobility, so the trace
follows A to where the run itself finds it; the buildings are the venue's own, named in the
document, and the central building costs a wave 16 dB. Each traced link carries a copy of where
its ends stand and of the route the pedestrian walks — the nodes' `position_m` and the bundle's
profile's mobility, written as the profile writes them — and the ray caster follows that copy and
never the nodes, so the compiler refuses a link whose copy differs from its node: to move the
pedestrian or to change its route in a scenario is to change it in the binding's links too, and
a link that holds a walking node still is refused as well. The engine holds each sample until the
next. A Radio Interface under `measured_loss_trace` takes the whole loss of each of its links
from the trace, so each example gives its three profiles in that mode in place of the bundle's
`physical_model`, and names a passthrough environment: the engine's own propagation stays out of
the run and keeps the page's law only for the coupling between the two terminals, which no trace
covers. Nothing measured stands behind the trace, since it is computed from the venue's geometry:
the compiler takes the binding of the ray caster as what covers the traced Radio Interfaces, the
run's `Confidence Level` is `model_assumption`, and its manifest names `builtin_ray_caster` as the
tracer of its channel.

**What the runs show.** A is behind the building from 15 s to 35 s of its walk, and in the two
runs its uplink delivers:

| Stretch of the walk | `campus_walk.yaml` (alike) | `campus_walk_pedestrian_first.yaml` |
| --- | --- | --- |
| before the building, 0 to 15 s | 250 packets a second | 300 packets a second |
| behind the building, 15 to 35 s | 122 packets a second | 146 packets a second |
| past the building, 35 to 60 s | 250 packets a second | 300 packets a second |

Terminal B's uplink delivers 250 packets a second under the alike turn and 200 under the other,
over the whole of each run: its link never meets the building. Under the alike turn the run sends
42,000 packets and delivers 36,374, where the same scene without the blockage delivers 39,000:
A's uplink delivers 12,442 of its 18,000 packets, of which 7 are lost behind the building after
their last attempt and 5,551 are waiting in A's queue when the run ends — 3,000 because A asks for
a fifth more than the alike turn carries, and 2,551 more because a packet that fails behind the
building is sent again, and every attempt takes one of A's slots. Terminal B's uplink delivers all
15,000 of its packets. Under the pedestrian-first turn the run delivers 35,844, against 38,999
without the blockage: A's uplink delivers 14,912 of its 18,000, 78 lost behind the building after
their last attempt and 3,010 waiting in A's queue at the end, because past the building A's turn
carries exactly its load and a backlog made behind the building is never worked off; and 3,000 of
B's 15,000 uplink packets wait in B's queue, as they do without the blockage, since B asks for a
quarter more than its smaller turn carries. The station's downlink to A, at 50 packets a second,
delivers 2,932 of its 3,000 in each run. The bundle's default analyzer, `analyzer.delivery_stats`,
reports each flow's own count with the run's results, which the console's page of the run shows.

**Where the engine stands against the page's numbers.** The page's model is small and written
down in full, and `presets_examples/README.md` says, under *What the engine reaches of the page's
conclusions*, which of its numbers the engine approaches and which it cannot: in short, the loss
of the link is the page's law to a third of a decibel, the blockage is the page's 16 dB over the
same stretch of the walk to a tenth of a second, and the engine's rates are the engine's own,
since its turn carries one packet a slot where the page's carries up to four. The engine reaches
the page's four conclusions: A's rate falls behind the building and recovers, B's does not change,
the turn that favours A lifts its rate behind the building, and packets are conserved — the last
two checked in `tests/test_engine_ref_twin/test_campus_walk_stations.py`, and the first two in one
run of the walk in `tests/test_engine_ref_twin/test_campus_walk_blockage.py`.

## Replaying measured data

A measured trace is brought into the store with `wsim ingest` and reaches the engine through the
`plugins_examples.measured_replay` plugin, which the scenario binds by name:

```sh
uv run wsim ingest scenarios_examples/data/measured_loss_trace.csv \
    --adapter link_loss_or_snr --asset-id measured-link-loss \
    --binding scenarios_examples/data/measured_loss_trace_binding.yaml
uv run wsim run scenarios_examples/measured_link_replay.yaml
```

The run delivers 5 of its 5 packets. Every packet arrives with the measured loss applied — the
received power is the transmit power (20 dBm) minus the traced 90 dB, so −70 dBm — and its
`Confidence Level` is `hybrid_calibrated`: the trace is measured, but it reaches the engine through
a plugin. The asset is registered once per store; `wsim ingest` of the same file is idempotent.

## Satellites: one pass over the park

`leo_single_pass.yaml` is the first validation experiment of the satellite line (ADR-0015). It names
the first generation of Starlink (`starlink-gen1@1.0.0`, one of the four `Constellation` presets in
`presets_examples/constellations.py`) and declares one of its satellites as a `Satellite Node`: plane
66, satellite 5 of the first orbital shell (`shell-550-53`, 550 km, 53°). One terminal stands at the
assumed place of the park, 30° north and 120° east, said in `ground_origin`; the two are joined by a
`Service Link` in Ku band. Nothing is transmitted: the experiment is the geometry alone, and the
run's `Confidence Level` is `model_assumption`. How a packet is judged over a satellite link is
the next example, `leo_bent_pipe.yaml`.

With the phases the preset gives its shell at the start of the simulation, that satellite rises over
the park at about 562 s, passes closest at about 943 s at 88° of elevation, and sets at about 1324 s;
the scenario runs for 1,400 s to hold the whole pass. The engine traces what the terminal sees of the
satellite — its elevation, slant range, one-way delay and `Carrier Doppler Shift`, and whether it is
visible — at every refresh of its coupling, every 0.1 s, as `satellite_geometry` events in the run's
event trace. The same document and the same seed always write the same curves; the tests hold them
where 3GPP and the geometry fix them (`tests/test_satellite/test_leo_single_pass.py`).

A gateway serves the curves of a run as one series per terminal and satellite, in time order:

```
GET /api/v1/runs/{run_id}/satellite-curves
```

From Python, the curves are read out of the store through the canonical reader of the event trace:

```python
from wsim.runtime import read_event_trace_parquet, trace_uri
from wsim.store import SqliteArtifactStore

with SqliteArtifactStore(store_root) as store:
    manifest = store.get_run_manifest(run_id)
    digest = manifest.artifact_checksums["event_trace"]
    path = store.verify_file_sha256(trace_uri("event_trace", digest), digest)
    samples = [
        {"sim_time_s": event.sim_time_s, **event.payload}
        for event in read_event_trace_parquet(path)
        if event.event_kind == "satellite_geometry"
    ]
```

**Budget and what was measured.** Every satellite experiment is given a budget of running time and
memory before it is built (Round 5). This one was given 60 s of wall time and 1 GB of memory for
`uv run wsim run scenarios_examples/leo_single_pass.yaml` on the machine it was written on (an
Apple M4 Max with 128 GB). Measured there with `/usr/bin/time -l`, three times: 2.4 to 2.5 s of
wall time and a peak resident set of 238 to 242 MB. The run holds 14,001 samples of the geometry and as many refreshes of the coupling; nothing
else is computed, as no satellite other than the one the terminal is linked to is simulated.

## Satellites: a packet over a Transparent Payload

`leo_bent_pipe.yaml` is the second scenario of the satellite line (ADR-0015, "Delay and Doppler"
and "Two payloads, the transparent one first"). A terminal and a gateway stand at the park and are
joined through one satellite of `starlink-gen1@1.0.0` — plane 11, satellite 0 of the shell at
570 km — by four `Logical Link` s: the terminal's `Service Link` up and down, and the satellite's
`Feeder Link` up and down. The constellation's payload is transparent, so each pair of links is one
radio path: a packet the terminal sends is judged once, at the gateway, from the two links, and
its delay is that of the two legs summed — about 3.8 ms for a satellite at 570 km overhead. A
`signal_arrived` event is traced at the arrival of every packet, with its delay, and each packet
record is dated by its arrival.

The environment names `prop.ntn_38_811.v1`, the channel of TR 38.811. A link between a satellite and
the ground takes the loss of the report — the free space loss at the slant range, the shadow fading
and the clutter of a state of line of sight drawn for the link from the run's seed, the gases of the
atmosphere, and here the scintillations, which the scenario switches on — and the satellite's
antenna gives the gain of the beam that serves the node on the ground, for the band the preset names
(Ku on the service link, Ka on the feeder link) and the antenna the preset takes from TR 38.821.
The satellite serves a node on the ground while the node stands inside the pattern of its nineteen
beams, which lie about the nadir and move with the satellite; outside it, a packet sent through the
satellite is refused with `LINK_OUTAGE` before it goes on the air. In Ku band the pattern is a few
tens of kilometres across, so the park is served for a few seconds around the closest approach of
the pass, at about 513 s: the two flows run from 505 s to 522 s, and 1,027 of their 3,400 packets
are delivered while the rest are refused. How a satellite steers its beams over a terminal
is left to the work on beams (`docs/design/ntn-link-tier.md`, "What is assumed, and what is
left").

The gateway hears the feeder link on a dish of 45 dBi pointed at the zenith, and the terminal is a
VSAT of TR 38.821 — a 60 cm antenna of about 35 dBi pointed at the zenith, transmitting at 33 dBm
over 250 MHz — so that the uplink closes at the satellite and the downlink at the gateway. The
ground antennas do not track the satellite in this scenario: their pointing is fixed, and the
budget is at its best at the closest approach.

**Budget and what was measured.** This scenario was given 60 s of wall time and 1 GB of memory for
`uv run wsim run scenarios_examples/leo_bent_pipe.yaml`. Measured with `/usr/bin/time -l` on the
same machine as above, three times: 4.35 to 4.50 s of wall time and a peak resident set of 267
to 268 MB; the run holds 5,300 refreshes of the coupling and 10,523 packet records.

## Reading the result of a run

Without `--json` a command prints a one-line summary: the run id, its state, how many packets were
delivered, and the mean SINR. With `--json` it prints the platform's own model — for a run the
`RunManifest`.

The packet trace itself is archived in the store as Parquet. The command line has no command that
reads it back; this is the Python for it:

```python
from wsim.runtime import packet_trace_uri, read_packet_trace_parquet
from wsim.store import SqliteArtifactStore

with SqliteArtifactStore(store_root) as store:
    manifest = store.get_run_manifest(run_id)
    digest = manifest.artifact_checksums["packet_trace"]
    path = store.verify_file_sha256(packet_trace_uri(digest), digest)
    records = read_packet_trace_parquet(path)
```

## Writing a scenario

- A document is YAML or JSON. It is checked against `schemas/scenario_spec.schema.json` (a
  `ScenarioSpec`) or `schemas/experiment_spec.schema.json` (an `ExperimentSpec`) before it is used.
- Every Engine Primitive a scenario names (`mob.static.v1`, `ant.isotropic.v1`, `mac.tdma.v1`,
  `prop.log_distance.v1`, `traffic.cbr.v1` in `plain_link.yaml`) and the parameters given to it must
  exist in the Engine Capability Manifest of the engine that runs it. The command line runs the
  Python reference engine, whose manifest is `wsim.engine_ref.reference_capability_manifest()`.
- An `ExperimentSpec` embeds its scenario. Each key of `sweep_params` is a dotted path into that
  scenario, and every value in its list produces one variant; `seed_list` repeats each combination
  once per seed.

## Adding an example

1. Put the document in this directory.
2. Say what it must produce — its `Confidence Level`, the packets sent and the packets delivered —
   in `EXPECTED` of `tests/test_gateway_and_cli/test_examples.py`.
3. If it binds a Collected Data Asset, ship the raw export and its Binding Map under `data/` and add
   the asset to `INGESTS` in the same file.
