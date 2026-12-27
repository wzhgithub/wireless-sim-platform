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
| `leo_single_pass.yaml` | `ScenarioSpec` | The first validation experiment of the satellite line (ADR-0015): one terminal at the park and one pass of a satellite of the Starlink shell at 550 km, under the `starlink-gen1` constellation, with the terminal's traffic carried to a gateway through the satellite; the curves of the pass in the run's event trace and the curve of throughput against time in the run's delivery curve |
| `leo_bent_pipe.yaml` | `ScenarioSpec` | A packet judged over a `Transparent Payload`: a terminal and a gateway at the park joined through one satellite of Starlink by its `Service Link` and its `Feeder Link`, under the channel of TR 38.811 (`prop.ntn_38_811.v1`), with the delay of both legs in every record |
| `leo_park/leo_park_by_satellite.yaml` | `ScenarioSpec` | The second validation experiment of the satellite line (ADR-0015), its main case: the park's terminals under the first shell of Starlink with the park's stations taken out, every terminal reaching the network by satellite alone under the handover between satellites (below) |
| `leo_park/leo_park_by_stations.yaml` | `ScenarioSpec` | The second experiment's control: the same terminals served by the park's five stations as on the ground, the satellites declared as well (below) |

Raw exports and Binding Maps that an example needs are kept under `data/`: the loss trace of
`measured_link_replay.yaml` and its Binding Map are `data/measured_loss_trace.csv` and
`data/measured_loss_trace_binding.yaml`. The two cases of the second experiment are kept under
`leo_park/`, beside the module that writes them and the command that reads their measures: each
runs for minutes, so `tests/test_gateway_and_cli/test_examples.py` does not run them whole —
`tests/test_satellite/test_leo_park.py` validates them through the command line and runs a short
cut of each.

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
uv run wsim run scenarios_examples/leo_park/leo_park_by_satellite.yaml   # the park by satellite alone (minutes)
uv run wsim run scenarios_examples/leo_park/leo_park_by_stations.yaml   # the park by its stations (minutes)
```

`plain_link.yaml` delivers 5 of its 5 packets, with a mean SINR of 22.6 dB. `tdma_backbone.yaml`
delivers 10 of its 10 packets, and its power loop steps the terminals' transmit powers down at
each decision instant where a change is still needed;
`red_blue_jamming.yaml` delivers 3 of its 5 packets: the first ones get through while the red
jammer stands by, and once a blue reception has been adjudicated the jammer's pulses keep the rest
from arriving. `leo_single_pass.yaml` delivers 84 of its 10,000 packets, in the seconds around the
closest approach of the pass (below). The same document and the same seed always give the same run
id and the same results; `--seed <n>` runs another seed. The two cases of the second experiment
are below, under "Satellites: the park by satellite alone and by its stations".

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

`leo_single_pass.yaml` is the first validation experiment of the satellite line (ADR-0015; Q35). It
names the first generation of Starlink (`starlink-gen1@1.0.0`, one of the four `Constellation`
presets in `presets_examples/constellations.py`) and declares one of its satellites as a
`Satellite Node`: plane 20, satellite 19 of the first orbital shell (`shell-550-53`, 550 km, 53°).
One terminal and one gateway stand at the assumed place of the park, 30° north and 120° east, said
in `ground_origin`, joined through the satellite by its `Service Link` and its `Feeder Link` under
the channel of TR 38.811 (`prop.ntn_38_811.v1`). The run's `Confidence Level` is
`model_assumption`. How a packet is judged over the satellite is the next example,
`leo_bent_pipe.yaml`, which this one now shares its assumptions with: a VSAT of TR 38.821 at the
terminal, a dish of 45 dBi at the gateway, and a satellite feeding in Ka band.

With the phases the preset gives its shell at the start of the simulation, that satellite rises over
the park at about 1151 s, passes closest at about 1398.8 s at 89.6° of elevation, and sets at about
1647 s; the scenario runs for 1,700 s to hold the whole pass. The engine traces what the terminal
sees of the satellite — its elevation, slant range, one-way delay and `Carrier Doppler Shift`, and
whether it is visible — at every refresh of its coupling, every 0.1 s, as `satellite_geometry`
events in the run's event trace. It traces nothing of the gateway: a gateway is a `Feeder Station`,
joined to the satellite by its `Feeder Link`, and the engine observes no `Feeder Station`, its beams
carrying the `Service Link` s of terminals (ADR-0015, "The beams, the handover between satellites
and the measures, as built"). The same document and the same seed always write the same curves; the
tests hold them where 3GPP and the geometry fix them (`tests/test_satellite/test_leo_single_pass.py`).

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
        if event.event_kind == "satellite_geometry" and event.target_id == "node:ue"
    ]
```

### The curve of throughput against time

Two flows run from 1,150 s to 1,650 s, over the whole pass and a little beyond: the terminal sends
the gateway 10 packets a second and the gateway sends the terminal 10 packets a second, 128 bytes
each at MCS 0. What became of them, second by second, is the run's **delivery curve**: a row for
every second of the run with the packets offered, delivered and lost in that second, the share
lost, the bytes delivered and the throughput they make, and the mean delay of the delivered packets
from their generation to their arrival. A packet counts in the second in which it was generated. The
runner computes the curve from the run's packet records and its `packet_generated` events and
archives it beside the traces of every run over a `Constellation`, as the `delivery_curve` entry of
the `RunManifest`'s `artifact_checksums` (`wsim.runtime.delivery_curve`). The rows add up to the
run's own summary: 10,000 packets offered, 84 delivered, 9,916 lost.

The pass delivers in five seconds and in no other:

| Second | Packets offered | Delivered | Lost | Share lost | Throughput | Mean delay |
| --- | --- | --- | --- | --- | --- | --- |
| 1396 | 20 | 4 | 16 | 0.80 | 4,096 bit/s | 7.386 ms |
| 1397 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.386 ms |
| 1398 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.385 ms |
| 1399 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.385 ms |
| 1400 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.386 ms |

In every other second from 1,150 s to 1,649 s all 20 packets offered are lost, with the share lost
at 1.00, and no packet is offered before or after. The delivered packets arrive between 1,396.80 s
and 1,400.91 s, around the closest approach of the pass; their mean SINR is 21.3 dB, from 10.9 dB
to 30.5 dB. Their mean delay of 7.386 ms is the two legs
of the path over the satellite — 550 km each way at the closest approach, 3.67 ms — plus the
airtime of the packet and, for the gateway's packets, the wait for the gateway's slot in the frame
of 10 ms. Every packet that goes on the air is delivered; the 39,664 records of `LINK_OUTAGE` are
the attempts refused before the air, four to a lost packet.

**Why the curve is five seconds long.** A satellite serves a node on the ground while the node
stands inside the pattern of its nineteen beams, which lie about the nadir and move with the
satellite (Q51). In Ku band at 550 km the pattern is some 35 km across and crosses the park at
7 km a second, so the park is served for about four seconds around the closest approach and for no
other instant of the pass, however high the satellite stands. Of the satellites of the shell that
pass over the park in the first hour, the one the experiment follows passes nearest the zenith, 4 km
beside it; the satellite it followed before this one passed 20 km beside the zenith, outside the
pattern, and would have delivered nothing. How a satellite steers its pattern over a terminal is a
decision for the work on beams (`docs/design/ntn-link-tier.md`, "What is assumed, and what is
left"), and the second experiment will show what it changes.

The table of the run is kept with the example as a document a person can read,
`results/leo_single_pass_delivery_curve.csv`: one row for each of the 500 seconds in which a packet
was offered, with the columns of the delivery curve. It is the archived curve of the run laid out by
`delivery_curve_csv`, and `tests/test_satellite/test_leo_single_pass.py` holds the document to what
the command makes. To write it again from a run:

```python
from wsim.runtime import delivery_curve_csv, delivery_curve_uri, read_delivery_curve_parquet
from wsim.store import SqliteArtifactStore

with SqliteArtifactStore(store_root) as store:
    manifest = store.get_run_manifest(run_id)
    digest = manifest.artifact_checksums["delivery_curve"]
    path = store.verify_file_sha256(delivery_curve_uri(digest), digest)
    curve = read_delivery_curve_parquet(path)
text = delivery_curve_csv(curve, every_second=False)
```

**Budget and what was measured.** Every satellite experiment is given a budget of running time and
memory before it is built (Round 5). With its traffic, this one was given 60 s of wall time and
1 GB of memory for `uv run wsim run scenarios_examples/leo_single_pass.yaml` on the machine it was
written on (an Apple M4 Max with 128 GB). Measured there with `/usr/bin/time -l` on the engine as it
stands after the two parts of the satellite line were reconciled, three times with other lines of
work running on the same machine: 10.4 to 10.6 s of wall time and a peak resident set of 636 to
647 MB. The run holds 17,001 refreshes of the coupling, 17,001 samples of the geometry (the
terminal's alone, for the gateway is not observed), 10,000 packets and 39,748 packet records. Its
curve is what it was before the reconciliation, digest for digest: the same packet trace and the
same delivery curve, 84 packets delivered in the same five seconds.

**What the reconciliation changed in the cost.** Before it the same command took 9.7 to 9.9 s and
529 to 553 MB; run side by side on the same machine, the two engines give 9.8 to 10.0 s and 539 to
544 MB before it and 10.7 to 10.9 s and 638 to 646 MB after it. The most of the growth is not the
satellite work: the runner imports PyTorch to name the host's GPU in the manifest (ADR-0016), which
adds about 170 MB and 0.4 s before the run starts. The reconciliation itself takes about 70 MB back,
as the gateway's view of the satellite is no longer traced and the event trace holds half the
samples of the geometry, and adds about 0.4 s to the run; at every instant the engine now scans
the sky over the terminal's cell of the ground, and at every sample it reads the terminal's place
in the beams. Before the experiment carried traffic the same budget covered it in 2.5 s and
240 MB; a run offering 20 packets a second each way took 12.5 s and 727 MB, and the rate was halved
to keep the memory well inside the budget.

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
the pass, at about 513 s: the two flows run from 505 s to 522 s, and 921 of their 3,400 packets
are delivered while the rest are refused (1,027 until the frame in which the channel reads the
beams was set to the one the geometry reads them in; `docs/design/ntn-link-tier.md`, "One
correction on the way"). How a satellite steers its beams over a terminal
is left to the work on beams (`docs/design/ntn-link-tier.md`, "What is assumed, and what is
left").

The gateway hears the feeder link on a dish of 45 dBi pointed at the zenith, and the terminal is a
VSAT of TR 38.821 — a 60 cm antenna of about 35 dBi pointed at the zenith, transmitting at 33 dBm
over 250 MHz — so that the uplink closes at the satellite and the downlink at the gateway. The
ground antennas do not track the satellite in this scenario: their pointing is fixed, and the
budget is at its best at the closest approach.

**Budget and what was measured.** This scenario was given 60 s of wall time and 1 GB of memory for
`uv run wsim run scenarios_examples/leo_bent_pipe.yaml`. Measured with `/usr/bin/time -l` on the
same machine as above, three times: 4.1 to 4.4 s of wall time and a peak resident set of 247
to 250 MB; the run holds 5,300 refreshes of the coupling and 10,839 packet records.

## Satellites: the park by satellite alone and by its stations

`leo_park/leo_park_by_satellite.yaml` and `leo_park/leo_park_by_stations.yaml` are the second
validation experiment of the satellite line (ADR-0015, "Three milestones and four experiments";
Q35, and the conventions of the record's fourth and fifth rounds): the park's terminals under the
first shell of Starlink, in two cases that differ in one thing — how the terminals reach the
network. The park is the one the appearance line rebuilt: its 144 pedestrians walk and its 32
vehicles drive on the routes of the reference page, its five stations grant the uplink
(`mac.ul_grant.v1`), its policy hands a terminal from station to station as it moves, and every
station hands what it receives to a core gateway, where the traffic of every terminal ends.
`leo_park/build.py` writes both documents from the park's own builder
(`presets_examples/venues/campus_binjiang.py`: its terminals, where the page starts each, how each
moves and what each sends), and writes them again with `uv run python -m
scenarios_examples.leo_park.build`. Each case is run with one command, from the repository root:

```sh
uv run wsim run scenarios_examples/leo_park/leo_park_by_satellite.yaml --store-root <a directory outside the repo>
uv run wsim run scenarios_examples/leo_park/leo_park_by_stations.yaml --store-root <a directory outside the repo>
```

* **The main case, `leo_park_by_satellite.yaml`.** The park's five stations are taken out, and with
  them the park's own policy of handover between stations (`plugins_examples.handover_a3`), which
  has no station left to hand a terminal over to. Every terminal reaches the network by satellite
  alone: a `Service Link` to each satellite whose beams pass over the park in the run, the policy
  of handover between satellites (`plugins_examples.handover_satellite`, at its defaults and
  polled every 100 ms) bound over every terminal, and its traffic carried on over the satellite's
  `Transparent Payload` to the park's one `Feeder Station`, `gw`, which stands at the park's centre
  with the first experiment's gateway radio and hands what it receives on to the core. A terminal
  that speaks to a satellite speaks in its band: it mounts the first experiment's VSAT — 33 dBm
  over 250 MHz in Ku band, a 60 cm antenna of about 35 dBi pointed at the zenith — and sends in a
  transmit slot of its own, which the engine assigns to it.
* **The control, `leo_park_by_stations.yaml`.** The park as it ships: its five stations, granting
  the uplink of its terminals in band n78; its policy, handing a terminal from one station to
  another as it moves; and each station handing what it receives to the core over its backhaul. The
  two satellites and the `Feeder
  Station` are declared as well, under the same constellation and the same channel, so that the
  run takes the engine's satellite path — every link carries its delay of propagation — and the
  two cases differ in the access alone. A link between two nodes on the ground keeps the park's
  log-distance model, of exponent 3. No terminal is linked to a satellite in the control, so the
  handover between satellites is bound nowhere there: it would have nothing to decide.

**What stays of what the rebuilt park added.**

* **The core gateway stays in both cases**, so that the traffic of every terminal ends at the same
  node and the two cases differ in the access alone. In the control the stations hand the core
  what they receive, as the park ships. In the main case the stations' backhauls are gone with the
  stations, so the `Feeder Station` is given one of its own: the park's backhaul radio of a
  station — a dish of 30 dBi pointed from where the Feeder Station stands at the core, sending in
  a slot of 0.72 ms — over a `Backbone Link` to the core's first interface. A packet's path is
  terminal, satellite, Feeder Station, core; in the control it is terminal, station, core. The
  last hop is the park's in both.
* **The granted uplink stays in the control and cannot in the main case.** A terminal that mounts
  `mac.ul_grant.v1` transmits only with a grant of its station, and the Scenario Compiler refuses
  a link from it to anything but a station that grants; a satellite is no station. Nor is the VSAT
  given blocks from the beam that holds it (`mac.prb_ofdma.v1`), the engine's other way of an
  uplink over a `Service Link`: a terminal in no beam would then keep everything it is offered,
  and the run would deliver, in two passages of seconds, the packets offered in the twenty-three
  minutes before the first of them, with a delay that measured the wait for a beam and not the
  access. The VSAT sends in a transmit slot of its own instead, as the first experiment's terminal
  does: the first experiment's slot of 1 ms, in a frame of 50 slots so that each of up to fifty
  terminals has a slot of its own. A packet waits for its slot at most 50 ms, where the park's own
  terminal waits at most one slot of 5 ms for a grant. A packet offered while no beam holds its
  terminal is refused before the air with `LINK_OUTAGE` and lost.

**How the terminals are kept on their loops for the longer run.** The park's run is sixty seconds
and this one is 2,260. The builder holds nothing still and changes nothing in a terminal: every
pedestrian and every vehicle keeps the `Node Profile` the park gives it, `mob.waypoints.v1` over a
closed loop whose corners are offsets from where the page starts it, so it goes round its loop and
comes back to where it began, for as long as the run lasts; its position is a closed form of the
virtual time and never integrated, so it is on its loop at the end of the run as at the start. A
pedestrian takes 279 to 1,105 s to go round its loop and a vehicle 115 to 345 s, so each goes round
at least twice. The builder changes the run's `duration_s` and each flow's `stop_s` to 2,260 s, and
nothing else: in the control the park's policy hands the terminals from station to station as they
move, and in the main case they walk and drive under the satellites' beams as they are.

**What is assumed, and used (Q50).** The park stands at 30° north and 120° east, said in
`ground_origin`, where the constellation's one `Feeder Station` stands too. The constellation is
the first generation of Starlink as authorised (`starlink-gen1@1.0.0`), and the experiment is under
its first orbital shell alone (`shell-550-53`: 550 km, 53°, 72 planes of 22 satellites, 1,584 in
all). The channel is that of TR 38.811 (`prop.ntn_38_811.v1`) in a suburban environment with the
scintillations switched on, as in the first experiment; the run's `Confidence Level` is
`model_assumption`. The traffic is the park's within capacity (Q37): a pedestrian offers two
packets a second, a vehicle six and a camera eight — twice what they were first given — 64 bytes
each in the most robust modulation, from the start of the run to its end.

**The satellites the run declares, and how long it is.** With the phases the preset gives its shell
at the start of the simulation, the beams of two of the shell's 1,584 satellites pass over the park
in 2,260 s and no other's does — by the mathematics of orbits and the layout of the beams, which
`tests/test_satellite/test_leo_park.py` holds. They are plane 20, satellite 19 (`sat-1`), the
satellite of the first experiment, whose beams hold the park's terminals from about 1,396.7 s to
1,401.0 s, and plane 67, satellite 0 (`sat-2`), from about 2,248.6 s to 2,251.1 s. `sat-1` is
visible from the park from 1,151 s to 1,647 s and `sat-2` from 2,002 s to the end of the run, and
each serves it for a few seconds of that time. In Ku band the pattern of a satellite's nineteen
beams is some 34 km across — a half-power beamwidth of 0.80°, as the preset takes its antenna from
TR 38.821 Set 1 — and crosses the park at 7 km a second; the park's terminals spread over 804 m by
587 m, which the pattern crosses in a quarter of a second, so a passage holds them all within a
second of one another. The documents declare those two satellites and no others: none of the
other 1,582 brings its beams over the park during the run, so no terminal could be handed to one,
while the engine would observe each of them from each terminal at every refresh of the coupling
while it stood above the park's horizon, which is the cost its rule for observed satellites was
written to keep down. The run lasts 2,260 s so that a terminal lives through both passages and
changes satellite once.

**The terminals the run keeps, and the budget.** Every satellite experiment is given a budget of
running time and memory before its first full run (Round 5). The budget of each case is what it
was: **20 minutes of wall time and 8 GB of memory** — twenty times the first experiment's time and
eight times its memory. The rebuilt park costs more per terminal than the park the experiment was
first measured on. The engine traces what each terminal sees of each satellite it is linked to at
every refresh of the coupling, ten times a second, and rebuilds the park's `Interference Coupling`
at every refresh, so the cost of a run grows with the terminals and with the seconds together; the
park's traffic within capacity is twice what it was first given; and each packet a terminal offers
without service leaves four records of attempts refused before the air. Probes of 20 to 1,500 s,
before any full run, gave this:

| Case | Terminals | Seconds of the run | Wall time | Peak memory |
| --- | --- | --- | --- | --- |
| By satellite | 25 | 20 | 5.2 s | 0.38 GB |
| By satellite | 25 | 60 | 13.5 s | 0.52 GB |
| By satellite | 25 | 300 | 68 s | 1.37 GB |
| By satellite | 25 | 600 | 133 s | 2.36 GB |
| By satellite | 25 | 900 | 200 s | 3.15 GB |
| By satellite | 25 | 1,500 | 363 s | 5.10 GB |
| By satellite | 22 | 300 | 57 s | 1.24 GB |
| By satellite | 22 | 1,500 | 316 s | 4.67 GB |
| By its stations | 25 | 20 | 4.5 s | 0.36 GB |
| By its stations | 25 | 60 | 11 s | 0.45 GB |
| By its stations | 25 | 300 | 56 s | 0.95 GB |
| By its stations | 25 | 600 | 111 s | 1.52 GB |
| By its stations | 22 | 300 | 48 s | 0.93 GB |

By them, the main case with the 25 terminals the experiment kept before would end at about 7.6 GB,
within the budget by less than a twentieth, and the control at about 4.7 GB; with all 200 terminals
the main case would take about 70 minutes and some 60 GB and the control about an hour and some
40 GB. The duration stays, for it is what lets a terminal live through a change of satellite, and
the sample was cut instead: each case keeps **one terminal in ten of each kind of the park's, 22 of
its 200: 15 pedestrians, 4 vehicles and 3 cameras**, where it kept one in eight, 25. The measures
are the park's still: its terminals move within a kilometre of one another and see the same sky,
and what differs among them is the traffic of their kind and the stations they pass, which the
share keeps. The five stations all stay in the control, so each of its terminals is served by the
station the park's policy keeps as the best it hears; with fewer terminals the stations hear fewer
of them in one band, and the loss of the whole park on the ground is not what the control measures.

**What was measured.** With `/usr/bin/time -l` on the machine the other satellite experiments were
measured on (an Apple M4 Max with 128 GB, macOS 26.7), with nothing else of the platform running,
one full run of each case, of the document as it ships and with seed 42, on the engine of this
branch:

| Case | Terminals | Wall time | Peak memory | Within the budget |
| --- | --- | --- | --- | --- |
| `leo_park_by_satellite.yaml` | 22 | 434 s | 7.11 GB | yes (1,200 s, 8 GB) |
| `leo_park_by_stations.yaml` | 22 | 365 s | 4.70 GB | yes (1,200 s, 8 GB) |

Beside them, the same two cases on the park before it was rebuilt, with 25 terminals, took 306 s
and 6.24 GB and 137 s and 1.51 GB, and the same two documents on the engine before the timing of
the radio interface joined the satellite line, whose runs the record first named, took 462 s and
6.78 GB and 398 s and 4.57 GB. The main case holds 994,444 samples of the geometry (22
terminals, 2 satellites, 22,601 refreshes), 176,692 packets and 705,801 packet records; the control
176,692 packets, 356,767 records and 334 handovers between stations.

**The figures.** The two runs, with seed 42, read by the command below; `results/
leo_park_measures.csv` is the same figures as a document, one row a run. The run ids are those the
platform derives from each document alone with the engine of this branch, so the figures beside
them are the figures of these documents; the record was first written on the rebuilt park from runs
of the engine before the timing of the radio interface joined the satellite line, and the main
case's figures below say what moved and why. The figures measured on the park before it was rebuilt
stand beside them.

| Measure | By satellite alone, rebuilt park (`run-717b044ee0936af7421eb57645ec5023`) | By the park's stations, rebuilt park (`run-2cbd8ca35f5c64cbbd5f389024d3983e`) | By satellite alone, before (`run-e59a4bfe03b10ac45b7a53200519c6d7`) | By the park's stations, before (`run-175b8f61fba24d6b6c3d369f98dff569`) |
| --- | --- | --- | --- | --- |
| Terminals | 22 | 22 | 25 | 25 |
| Mean share of time with service | 0.0029 | 1.0000 | 0.0029 | 1.0000 |
| Mean seconds without service, a terminal | 2,253.5 s | 0.0 s | 2,253.6 s | 0.0 s |
| Worst seconds without service, a terminal | 2,253.7 s | 0.0 s | 2,253.7 s | 0.0 s |
| Changes of satellite, a terminal | 1.00 | 0.00 | 1.00 | 0.00 |
| Changes of beam, a terminal | 5.95 | 0.00 | 6.00 | 0.00 |
| Changes of station, a terminal | 0.00 | 15.18 | 0.00 | 0.00 |
| Throughput delivered, the park | 109 bit/s | 40,021 bit/s | 65 bit/s | 21,617 bit/s |
| Throughput delivered, a terminal | 5 bit/s | 1,819 bit/s | 3 bit/s | 865 bit/s |
| Delay of a delivered packet | 35.98 ms | 4.51 ms | 135.89 ms | 153.29 ms |
| Share of packets lost | 0.9973 | 0.0002 | 0.9970 | 0.00003 |
| Packets offered / delivered | 176,692 / 479 | 176,692 / 176,655 | 95,423 / 288 | 95,423 / 95,420 |

What serving by satellite alone costs, under the assumptions above:

* **It costs nearly all the service.** A terminal has service for 6.3 to 6.7 s of the 2,260 s —
  6.5 s on average, in the two passages — and none for the 2,253.5 s between and around them; the
  stations serve it throughout. Of the 176,692 packets offered, 479 are delivered, about all of
  those offered in the seconds of service, and three of them at a second attempt. Every packet that
  went on the air while a beam held its terminal was delivered; 176,210 others are refused before
  the air with `LINK_OUTAGE`, four records to a packet, and three, generated in the last 50 ms of
  the run, never reach a slot. The control delivers all but 37 of the same 176,692. Twice as many
  packets are offered as before, for the park's traffic within capacity is twice what it was first
  given, and the throughput delivered rises with them in both cases: 109 bit/s against 65, on 22
  terminals instead of 25.
* **The 35 packets the record first counted are the engine's, and not the experiment's.** The
  record was first written from two runs of the engine before the timing of the radio interface
  joined the satellite line, and its main case delivered 514 at 35.80 ms and 116 bit/s. That engine
  read the beams that judge a packet in a frame mirrored against the one the geometry reads them
  in, and so put on the air, and delivered, a few packets offered where no beam holds their
  terminal; this engine reads the beams in the geometry's frame when it judges each attempt, and
  refuses before the air, with `LINK_OUTAGE`, the packets offered where no beam holds their
  terminal at that instant. The correction is recorded in ADR-0015, "The timing of the radio
  interface", and in `docs/design/ntn-link-tier.md`, "One correction on the way"; a scenario that
  declares no timing, as these two do, shares it. Nothing else moved: the service is the same to
  every digit, for it is the geometry's, and the control delivers the same 176,655 packets at the
  same 4.51 ms, for no satellite takes part in it.
* **It costs the handovers, kept apart.** Every terminal changes satellite once, at 2,248.6 s to
  2,248.8 s, when `sat-1` no longer reaches it and `sat-2`'s beams arrive: the policy's decision,
  taken at once by its rule for a satellite that no longer reaches a terminal, without waiting for
  the hysteresis or the time to trigger, which have no part in the passage from one satellite's
  pattern to the next. Every terminal changes beam four times under `sat-1` as its pattern sweeps
  over the park — for one terminal, from beam 16 to 4, 6, 5 and 17 — and twice more under `sat-2`,
  except one pedestrian, who stands where the second passage is shortest and leaves its pattern a
  beam earlier: 5.95 changes of beam to a terminal, against 6.00 before. On the ground the rebuilt
  park's terminals change station 15.18 times each on average, where before they stood still and
  changed none: a camera never, a pedestrian from never to 15 times as its loop carries it between
  the cells of two stations, and a vehicle 33 to 81 times as it drives its ring round the park.
* **It costs delay now, and the frame of the VSAT is why.** In the control a packet waits for a
  grant: the park's stations grant the uplink in slots of 5 ms, the packet is 0.7 ms on the air to
  its station, and the station hands it to the core in a backhaul slot of 0.72 ms. The mean is
  4.51 ms, against 153.29 ms before the rebuild, when a packet waited for its terminal's slot in
  an access frame of 0.2 s. By satellite a packet waits for its terminal's slot in the VSAT's frame
  of 50 ms, is 0.7 ms on the air, travels the two legs over the satellite — 3.7 ms together near
  the zenith — and rides the same backhaul from the Feeder Station to the core. The mean is 35.98
  ms, against 135.89 ms before, when the VSAT sent in the park's frame of 0.2 s. So the main case's
  delay is now eight times the control's, and the satellite path accounts for 3.7 ms of the
  difference: the rest is the VSAT's frame, an assumption of this experiment and not a finding
  about a satellite network. The mean by kind is 20 to 40 ms for a camera's packets, 25 to 45 ms
  for a pedestrian's and 32 to 57 ms for a vehicle's, whose packets wait behind one another,
  against 2 to 6.5 ms for every kind on the ground.
* **What moving costs on the ground.** The control's 37 lost packets all went on the air and
  failed there — `CRC_FAILED` at each of their four attempts, at 5.6 to 10 dB of SINR, received at
  a station at −86 to −90 dBm against the −96 dBm of noise, where a delivered packet is received at
  −67 dBm or stronger — on the terminals that pass the edge of a cell as they move: 10 of one
  pedestrian's and 11 of one vehicle's. The stations refused none of their packets before the air,
  so every terminal had service throughout; the share lost is 0.0002 against 0.00003 before, when
  the terminals stood where the page starts them, each near a station.

The figure that surprises is still the share of service, and the model explains it as before,
with nothing bent: the pattern of a satellite's beams lies about the nadir and moves with the
satellite, as the owner chose over beams held on the ground (Q51), and the preset takes nineteen
beams of TR 38.821 Set 1, whose pattern in Ku band is 34 km across. A satellite therefore serves
the park only in the seconds in which its ground track passes within 17 km of it, which two of the
shell's satellites do in 2,260 s. That the park's terminals now walk and drive changes nothing
here: they move within less than a kilometre of one another, which the pattern crosses in a
quarter of a second, so each is served for 6.3 to 6.7 s where before each was served for 6.4 s. A
satellite that steered its beams over the terminals it serves, as the satellites of the
constellation do, is the work on beams (`docs/design/ntn-link-tier.md`, "What is assumed, and what
is left"), and neither the channel nor the policy was changed to produce these figures. The other
shells of the constellation (2,824 satellites at 540 to 570 km) are not in the experiment, by the
convention of the record's fourth round.

**Reading the measures again.** The measures are computed from what each run recorded — the
measures of a terminal in its manifest, and its traces — by `leo_park/measures.py`, which lays the
runs it is given side by side:

```sh
uv run python scenarios_examples/leo_park/measures.py --store-root <the store> \
    run-717b044ee0936af7421eb57645ec5023 run-2cbd8ca35f5c64cbbd5f389024d3983e
```

`--csv` and `--json` write the same figures as a row a run, and `--terminals` adds a table of every
terminal. For a terminal that a `Service Link` joins to a satellite the share of time with
service, the seconds without it and the two counts of handover are the engine's own, from
`terminal_service` in the run's manifest, where they are sampled at every refresh of the coupling.
The engine measures no service for a terminal on the ground; for the control's terminals the
seconds without service are read from the packet trace — the seconds in which an attempt at one of
their packets was refused before the air for want of a link, a route or a node in service — which
is coarser, for it sees a second only if the terminal offered a packet in it. The throughput, the
delay and the loss come from the packet records and the `packet_generated` events, by the rules of
the delivery curve; for a terminal linked to a satellite they agree with its record in the
manifest, and the test holds them to it.

## Reading the result of a run

Without `--json` a command prints a one-line summary: the run id, its state, how many packets were
delivered, and the mean SINR. With `--json` it prints the platform's own model — for a run the
`RunManifest`.

The packet trace itself is archived in the store as Parquet, and so are the engine event trace,
the control log and — for a run over a `Constellation` — the delivery curve; each is addressed by
its category in the manifest's `artifact_checksums`. The command line has no command that reads them
back; this is the Python for the packet trace:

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
3. If it is an experiment whose result a person should be able to read without running it, keep
   that result under `results/` as a document written from the run (as `leo_single_pass.yaml` keeps
   its delivery curve), and hold the document to the run with a test.
4. If it binds a Collected Data Asset, ship the raw export and its Binding Map under `data/` and add
   the asset to `INGESTS` in the same file.
5. An experiment that runs for minutes goes under a directory of its own, as the second
   experiment's two cases do under `leo_park/`, with the module that writes its documents and the
   command that reads its measures: the quality gate cannot run it whole three times over. A test
   then validates it through the command line, runs a short cut of it, and ties its recorded
   figures to the runs its documents make.

## Satellites: the price of the timing of the radio interface

The third experiment of the satellite line (ADR-0015, "Three milestones and four experiments") is
three `ExperimentSpec` documents, one for each of three orbits: `ntn_timing_leo_550.json`,
`ntn_timing_leo_1200.json` and `ntn_timing_geo.json`. Each puts one terminal, one satellite and one
gateway over a `Transparent Payload` under a `Constellation` the platform ships — the first shell of
Starlink at 550 km, the nearest preset to the 600 km of TR 38.821 (at either height nothing is
waited, but the offsets differ: eight slots of scheduling offset and a HARQ round trip of ten at
550 km, where the 8.005 ms that four legs of 600 km take would give nine and eleven); the preset at
1,200 km; and the geostationary preset — and gives the terminal the same traffic: a 64-byte packet every slot of 1 ms
to the gateway, as much as one transport block a slot. The terminal's Radio Interface declares the
timing of Release 17 under `ntn_timing` of `mac.prb_ofdma.v1`, and the sweep of each experiment is
the HARQ feedback: one variant keeps it on, the other switches it off on all sixteen processes of
the uplink, which is what a link of so long a delay asks of a design (TR 38.821, the clause on HARQ).
The figures of the six runs are kept as a document, `results/ntn_timing_harq.csv`, and held to the
engine by `tests/test_satellite/test_ntn_timing_experiment.py`.

```sh
export WSIM_STORE_ROOT="$HOME/wsim-store"
uv run wsim experiment scenarios_examples/ntn_timing_leo_550.json     # 550 km, feedback on and off
uv run wsim experiment scenarios_examples/ntn_timing_leo_1200.json    # 1,200 km, feedback on and off
uv run wsim experiment scenarios_examples/ntn_timing_geo.json         # geostationary, feedback on and off
```

What is built and where each number comes from is in `docs/design/ntn-link-tier.md`, "The timing of
the radio interface, as built". In short: a terminal served through a `Transparent Payload` starts
its uplink slot `k` early by the round trip of its path (TS 38.211 clause 4.3.1), so the gateway
hears every terminal of a beam in the same slot timing; a grant received in downlink slot `n` names
uplink slot `n + K2 + K_offset` (TS 38.214), where `K_offset` is the scheduling offset of Release 17,
taken here from the round trip at the reference point of the beam; and a transport block occupies
one of the terminal's HARQ processes until the gateway's feedback on it could come back and a
retransmission be granted — `1 + K2 + K_offset` slots after the slot it was sent in.

| Orbit | `K_offset` (slots) | HARQ round trip (slots) | Feedback | Offered | On the air | Delivered | Active (s) | Waiting for a feedback | Throughput while active | Mean delay |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| LEO, 550 km | 8 | 10 | on | 3,500 | 3,500 | 3,500 | 3.500 | 0.0 % | 512.0 kbit/s | 13.7 ms |
| LEO, 550 km | 8 | 10 | off | 3,500 | 3,500 | 3,500 | 3.500 | 0.0 % | 512.0 kbit/s | 13.7 ms |
| LEO, 1,200 km | 17 | 19 | on | 10,000 | 10,078 | 10,000 | 11.970 | 15.8 % | 427.7 kbit/s | 1,016 ms |
| LEO, 1,200 km | 17 | 19 | off | 10,000 | 10,085 | 10,000 | 10.090 | 0.0 % | 507.4 kbit/s | 73.0 ms |
| GEO, 35,786 km | 500 | 502 | on | 2,400 | 96 | 96 | 2.999 | 96.8 % | 16.4 kbit/s | 1,967 ms |
| GEO, 35,786 km | 500 | 502 | off | 2,400 | 2,400 | 2,400 | 2.400 | 0.0 % | 512.0 kbit/s | 752 ms |

*Active* is the time in which the terminal had a transport block in flight or ready to send — the
slot of its grant come; *waiting for a feedback* is the share of that time in which a block was ready
and no HARQ process could carry it; *throughput while active* is the payload delivered over the
active time.

**What the figures say.** With the feedback on, a terminal with a packet every slot sends sixteen
transport blocks — one on each HARQ process of its uplink — and then waits until the gateway's
feedback on the first could come back and a retransmission be granted: `1 + K2 + K_offset` slots
after it was sent. At 550 km that round trip is ten slots, fewer than the sixteen processes, and the
timing costs nothing: every slot carries a block. At 1,200 km it is nineteen slots, and the terminal
sends sixteen and waits three: it waits 15.8 percent of the time and keeps 84 percent of the rate,
16/19; the backlog this leaves behind is why the mean delay grows to a second. Over the
geostationary orbit the round trip is 502 slots and sixteen processes carry sixteen blocks in that
time: the terminal waits 96.8 percent of the time and keeps 3 percent of the rate. With the feedback
off, the terminal learns nothing of a block and its process is free for the next slot: every slot
carries a block on every orbit, and a block lost on the way is asked for again by the radio link
control after the round trip. No block is lost in these runs, so there the feedback costs nothing
but the waiting. The 78 blocks more on the air than offered at 1,200 km with the feedback on, and
the 85 with it off, are the blocks the channel failed at the edge of the pass, sent again: by HARQ
in the first case and by the radio link control in the second.

The mean delay with the feedback off over the geostationary orbit is 752 ms: the round trip of the
path, 499 ms, which a packet waits before its grant's slot comes and on the way to the gateway, and
the queue of packets ahead of it, for the terminal offers a packet a slot and sends one a slot.

**What the model assumes, besides the numbers of Release 17.** The terminal places its uplink in the
gateway's frame with a timing advance computed exactly, and the residual is zero. The gateway sends
its feedback on an uplink block in the slot after the one the block arrived in; the specifications
leave that instant to the gateway, and one slot is the engine's assumption. A HARQ feedback is a
timer, not a message on the air (ADR-0015), so it does not contend with the terminal's blocks at a
half-duplex gateway. Each document places the terminal where the beams of its satellite hold it —
under the pass the first experiment follows for the shell at 550 km, under the satellite of the
preset at 1,200 km that passes nearest the park (plane 2, satellite 0, at about 514 s), and at the
centre of the central beam of the geostationary preset, which points at 45 degrees of elevation —
and the gateway beside it, where the satellite's feeder beams reach.

**Budget and what was measured.** Each experiment was given a budget of 60 s of wall time and 1 GB
of memory for `uv run wsim experiment scenarios_examples/<document>`, which runs its two variants.
Measured with `/usr/bin/time -l` on the machine the other examples were measured on (an Apple M4
Max with 128 GB), once for each: `ntn_timing_leo_550.json` 17.2 s and 368 MB;
`ntn_timing_leo_1200.json` 36.9 s and 424 MB; `ntn_timing_geo.json` 13.5 s and 194 MB. The arm at
550 km spends its time on the 1,402 s of virtual time before and after its four seconds of traffic;
in the other two the variant with the feedback on takes the most, as the terminal waits with a
backlog that the scheduler looks at slot by slot.
