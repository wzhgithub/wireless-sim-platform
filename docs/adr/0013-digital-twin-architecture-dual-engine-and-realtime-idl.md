---
status: accepted
---

# A Digital Twin on two engine backends, with one real-time event format

This decision amends ADR-0011, which removed the engine with ns-3 linked and kept the one engine written in Python. The platform gains a `Digital Twin` — of a venue that exists only as a model, of a real venue calibrated by measurements, and of a live venue that reports on itself — and, beside it, a High-Speed Heterogeneous Network simulation of twenty base stations and a thousand terminals over sixty seconds. The Python engine remains the engine a job runs on unless the job asks for another: the containerized `ns-3 + 5G-LENA` engine is the second `Engine Backend`, reached through the same `SimulationEngineAdapter` seam. The frozen contracts are extended only by addition, and what was written before this decision reads as it did.

## The Digital Twin

A `Digital Twin` has five parts, and on the console's overview each opens into what it holds:

- **Physical entity.** The real venue and the equipment in it. What belongs to a `Live Site` is named in a `SiteBoundaryConfig` and is read and never changed: the gateway refuses a change to it with `403 SITE_BOUNDARY_LOCKED` and writes an `Audit Record`.
- **Virtual entity.** The venue as the platform holds it, a `TwinVenue`: its bounds, the obstacles and the scenery standing in it, and the routes through it. A venue is a document of its own, versioned apart from the `ScenarioSpec` that says what communicates in it, so that no venue adds a field to a scenario.
- **Twin data.** Everything the twin runs on and produces, with where each came from: `Collected Data Asset`s, archive curves, `Materialized IR`, `RunManifest`s, the frames of a playback, `Realtime Event`s and `Twin Snapshot`s.
- **Twin services.** What is done with that data: a playback window by window, an edit estimated at once and recomputed exactly, the timeline of a scene, comparison against a baseline, the recommendation of which base stations to leave on, the benchmarking of algorithms against one another, and the control of the job pipeline.
- **Connections.** The channels between the physical venue, its twin, the data and the services: import through a `Binding Map`, the Real-Time Event format below, the engine seam, and the console's own HTTP and WebSocket routes.

The platform is layered to match, and each layer owns directories of its own: site ingest (`wsim/adapters/`, `wsim/realtime/`), twin data (`wsim/contracts/`, `wsim/store/`, `schemas/`), model and simulation (`wsim/engine_ref/`, `wsim/engine_lena/`, `plugins_examples/`), twin services (`wsim/twin/`, `wsim/gateway/`, `wsim/scheduler/`), and the console (`web/src/`). Two concerns run through all five layers instead of belonging to one. The first is confidence and provenance: every card, chart and export carries a `ConfidenceLevel`, and the `RunManifest` behind it says what produced the numbers. The second is the boundary of the `Live Site` together with the terminology the console labels things with.

`User` keeps the meaning the glossary gives it: the person signed in. A `TerminologyProfile` lets a research group read its own words for the canonical terms, but `用户` and `User` are labels of `User` alone, and a `Terminal Node` is never called a user in any vocabulary. The contract refuses a profile that says otherwise.

## Two engine backends behind one seam

The compiler, the scheduler, the control bridge and the gateway know an engine only as the `SimulationEngineAdapter` seam, so which `Engine Backend` runs a job changes nothing above that seam. A job says which it asks for in `engine_backend`, and its `RunManifest` records which ran it.

- **`python_ref`**, the default: the engine in `wsim/engine_ref`, written in Python, with nothing to compile. It is the engine the repository's tests, examples and `Scenario Preset` bundles are verified with.
- **`ns3_5g_lena`**: ns-3 with the 5G-LENA module, built once into an image and run for each run as one container that has no network. It provides the 3GPP NR protocol stack — RRC and X2 handover, an OFDMA MAC that allocates `Physical Resource Block`s, and the TR 38.901 channel model — where the Python engine models these in its own way.

The container is spoken to over two channels that are kept apart. Control is a request and its answer on the container's standard input and output, one JSON object to a line (`hello`, `capability`, `prepare`, `step_until`, `snapshot`, `apply_knob`, `checkpoint`, `collect`, `shutdown`), and each request has a deadline. Everything large — the `BuildPlan`, the four `Materialized IR` files, a checkpoint and the traces a run produces — goes through the directory mounted for that one run, as Parquet files. A container that fails or exceeds its deadline is removed and its job fails. A job that asked for `ns-3 + 5G-LENA` is never run on the Python engine in its place, because its user would read the result as the containerized engine's. An `Engine Backend` that cannot be run on a host at all is listed as unavailable with the reason, and a job that asks for it fails with `503 ENGINE_UNAVAILABLE`.

The two backends publish `Engine Capability Manifest`s of one form and read and write the same `Materialized IR` and trace files. That is what lets one scenario run on both and their results be compared. Over the long term the NR semantics of 5G-LENA — its MAC, RLC, RRC and channel model — are to be brought into the Python engine part by part, with 5G-LENA as the reference the Python engine is checked against, until one implementation covers what both do.

## Coverage by ray tracing, with a fallback

Where the buildings of a venue are to block radio waves, a `Coverage Field` is computed by tracing rays through the venue's geometry. `Sionna RT` does this where it is installed, on a host with a GPU. It is an optional dependency (`sionna`) and not one of the core, which stays pure Python with nothing to compile. Where it is not installed, a built-in materializer does the tracing from the venue's 3D geometry alone. Both write a `ChannelTraceTensor`, which is the `Materialized IR` the engine reads, so one scenario compiles and runs the same way on a laptop and on a GPU server. A field says which of the two produced it.

## One format for real-time events

Whatever reports from a live site — where something is, what it measured, a change in its links, a fault or a jammer, the state of a node — enters the platform as a `RealtimeEvent` inside a `RealtimeEventBatch`. The batch is one envelope holding the stream it belongs to, whether it comes from a live site or from a replay, and at most five thousand events. An event gives its type, the collector's own name for the thing it reports on, and the time of the report. What an event carries beyond that is left open, so that a collector is not held back by the platform, and is checked when the event is taken in, one event at a time.

The events arrive by one of three routes: pushed over HTTP as JSON or NDJSON, pushed over a WebSocket, or fetched by the gateway from an address on a period. Only an `Administrator` may set up a poller, and only for a public host. Every event is then bound to a node of the scenario through the `Binding Map` of its stream and marked `live`, `stale`, `future` or `rejected`. An event that is refused is kept together with the reason, so that the panel which shows data arriving can show what went wrong with it.

## Considered Options

- **The Python engine by default, and `ns-3 + 5G-LENA` in a container as a second backend (chosen)**: the twin asks for two things at once. It needs an engine that runs anywhere and compiles nothing, and it needs the 3GPP protocol stack itself for checks where the lower layers matter. One engine gave only the first. Behind the seam the two are one engine to everything above it.
- **The Python engine alone, as ADR-0011 decided (not kept)**: it is what the repository is verified with, and it stays the default. What it cannot give is 3GPP's own protocol stack, which the twin's results are to be checked against.
- **The engine with ns-3 linked into the platform, as ADR-0001 intended (rejected)**: it would bring a library under the GNU General Public License and a C++ build into a platform whose users author Python and compile nothing. ADR-0011 also found that its parameters and its reported state differed from the Python engine's. A container keeps both out of the platform, and a job stating which engine it asks for makes the difference visible.
- **`Sionna RT` as a dependency of the core (rejected)**: it brings a GPU framework with it, and the platform would no longer run on a laptop that has none. The built-in materializer covers the geometry of a venue everywhere, and `Sionna RT` is used where there is a GPU.
- **A closed payload for each event type, refused by the model (rejected)**: a batch would then be refused as a whole for one malformed event. The four statuses exist to take the sound events and to account for the others.
- **The geometry of a venue added to `ScenarioSpec` (rejected)**: a scenario says what communicates and a venue says where. Putting the second into the first would change a frozen contract that every scenario is written against.

## Consequences

- ADR-0011 is amended on one point: there are two `Engine Backend`s, and a job chooses between them. Its other decisions stand. Users author Python and never compile C++ to use the platform, `EngineCapabilityManifest` and the field `ns3_baseline_id` keep their names, and the gateway's image holds Python packages only. The containerized engine is a separate image.
- A job may name an `Engine Backend` that the host cannot run. That job fails with `ENGINE_UNAVAILABLE`, and no other engine runs it.
- `RunManifest` and `JobRecord` say which `Engine Backend` ran a job or was asked for, and a manifest may also name the venue and the length of the statistics windows of its playback. These fields have defaults, so a manifest or a job recorded earlier reads as before, as a run of the Python engine on a scenario alone.
- `ScenarioSpec` and `BuildPlan` are unchanged. The venue, the scene that binds a venue to a scenario, snapshots, the frames of a playback, the requests and answers of the analyses, the results of algorithm benchmarks and the terminology profiles are models beside them. Each is frozen and refuses a field it does not declare.
- The store has eight more tables: venues, twin sessions, the scene library, snapshots,
  real-time streams and their pollers, terminology profiles, and the call records of the job
  pipeline. A session is the workbench a user has open on a scene, and the scene library is
  where a scene is kept for good. They are created in the way the twelve tables before them
  were, and they change none of those.
- An edit made to a scene while it runs takes effect at once as an estimate. The exact result comes from a recomputation that starts from the nearest checkpoint where the engine keeps one. An engine that keeps none is still an engine: saving and loading a checkpoint is a seam of its own, `CheckpointableEngineAdapter`, above the engine seam.
- The console loads Three.js from its own build and from no other site. Its security policy is unchanged.
- `websockets` is a dependency of the core, for the routes of the gateway and the console that run over a WebSocket. `sionna` is an optional dependency, and it is never installed with the core.
- The two backends are two models of the same physics, and a comparison of their results is a comparison of two models. The manifest of each run says which backend produced it.
