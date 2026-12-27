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
| `campus_walk.yaml` | `ScenarioSpec` | The `wsim.campus-walk` preset bundle under the turn that treats the terminals alike: the scene of the reference page 课题四 in the venue 步行园区 — one base station, Pedestrian A walking 80 m and Terminal B standing still, each sending uplink — under the page's law of distance alone, for 60 s: the page's 50 s walk and ten seconds standing still |
| `campus_walk_pedestrian_first.yaml` | `ScenarioSpec` | The same scene on the same bundle under the turn that favours the pedestrian: three uplink slots of every five go to A and two to B |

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
campus walk examples take the same bundle, `presets_examples/campus_walk.yaml`.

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
```

`plain_link.yaml` delivers 5 of its 5 packets, with a mean SINR of 22.6 dB. `tdma_backbone.yaml`
delivers 10 of its 10 packets, and its power loop steps the terminals' transmit powers down at
each decision instant where a change is still needed;
`red_blue_jamming.yaml` delivers 3 of its 5 packets: the first ones get through while the red
jammer stands by, and once a blue reception has been adjudicated the jammer's pulses keep the rest
from arriving. The same document and the same seed always give the same run id and the same
results; `--seed <n>` runs another seed.

## The scene of the reference page 课题四

`campus_walk.yaml` is the scene the platform ships for the venue 步行园区, and
`campus_walk_pedestrian_first.yaml` the same scene under the other turn of the uplink. Each sends
42,000 packets in its 60 s — the page's 50 s walk and ten seconds in which Pedestrian A stands still
— and delivers 39,000 under the alike turn, 38,999 under the other; no packet fails in either run.
The turns carry 650 packets a second. Under the alike turn Pedestrian A asks for a fifth more than
its turn carries, so 3,000 of its uplink packets are not delivered; under the pedestrian-first
turn it is Terminal B that asks for more than its smaller turn carries, and 3,000 of its are not.
All but one of these wait in their terminal's queue when the run is over. The one is a packet of
Pedestrian A's in each run — under the pedestrian-first turn its 18,000th and last, created at
59.9967 s — and it is on the air as the run ends: the run ends at 60.000 s, the instant at which the
engine opens Pedestrian A's first uplink slot of a new frame, so the packet leaves A's queue there
and its reception falls after the run. Under the alike turn 2,999 of A's packets wait in its queue
and one is on the air; under the other turn B's 3,000 wait and A's last is on the air. The bundle's
default analyzer, `analyzer.delivery_stats`, reports each flow's
own count with the run's results, which the console's page of the run shows. Compared flow by flow,
the two reports show the turns and nothing else: A's uplink is 300 packets a second under the turn
that favours it and 250 under the other, and B's 200 and 250, for the whole run.

Neither run carries the blockage. The loss of every link follows the page's law,
`43 + 30·log10(d)` dB; the 16 dB the page charges behind the central building is not in it, because
the engine's own propagation has no blockage in it and a channel trace cannot yet follow a walking
terminal. So A's uplink rate does not fall in the stretch where the page has A behind the building,
from 15 s to 35 s, and the page's first conclusion is not to be seen in these reports. The engine's
result with the blockage, at three stations of the walk, is in
`tests/test_engine_ref_twin/test_campus_walk_stations.py`; what the engine approaches of the page's
numbers, what it cannot, and what is still to be done before one run carries the walk and the
blockage together, is written under `presets_examples/README.md`.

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
