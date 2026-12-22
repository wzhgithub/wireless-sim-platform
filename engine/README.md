# wsim_engine — the Simulation Engine

The versioned C++20 core of the platform's `Simulation Engine`: a ns-3.43 baseline driven by
data (`BuildPlan`, `Materialized IR`, Control Knob commits) instead by hand-written C++ scenario
scripts (ADR-0001, ADR-0008). It is reached from Python only through
`wsim.engine_ns3.Ns3EngineAdapter`.

```
wsim_engine --export-manifest [--cpu-arch <arch>] [--out <path>]   Engine Capability Manifest
wsim_engine --export-ir-contracts                                  Materialized IR column contracts
wsim_engine --run --plan <build_plan.json> --seed <int> --out-dir <dir> [--ir-dir <dir>] [--serve]
wsim_engine --version | --help
```

Exit codes: `0` success, `1` the engine refused or failed a request (a JSON error object is
printed on stderr), `2` the command line is wrong.

## Building

The core depends on nothing but a C++20 compiler. The two optional backends are selected with
CMake options:

| Option | Default | Adds |
| --- | --- | --- |
| `WSIM_WITH_NS3` | `OFF` | The pinned ns-3 baseline: the engine's event clock, node mobility, antenna models and propagation loss come from ns-3 (`src/ns3/`). Needs an installed ns-3 CMake package (`find_package(ns3 3.43 CONFIG)`). |
| `WSIM_WITH_PARQUET` | `OFF` | Native reading of canonical Materialized IR Parquet files through Apache Arrow / Parquet C++ (`src/parquet/`). Without it the engine reads the JSON-lines mirror that the adapter writes (`Ns3BackendConfig(portable_ir_mirror=True)`). |

```sh
# On any host with a C++20 compiler: build the engine and run its self-tests.
cmake -S engine -B engine/build
cmake --build engine/build
ctest --test-dir engine/build --output-on-failure

# With the sanitizers on everything (AddressSanitizer, UndefinedBehaviorSanitizer).
cmake -S engine -B engine/build-asan -DWSIM_SANITIZE=ON
```

`engine/build/` is a build product and is not committed.

### The container image

`Dockerfile` builds one multi-arch image for `linux/arm64` (NVIDIA DGX Spark) and `linux/amd64`
(the x64 compute server), with ns-3 linked by default. Building it compiles ns-3, so it belongs on
a build host. On a builder with four CPUs it took about ten minutes; the build first downloads its
toolchain from the Debian mirrors, which takes longer when they are slow, and fails when they
cannot be reached (retry it):

```sh
docker buildx build engine/ \
  --build-arg BUILDARCH="$(docker info --format '{{.Architecture}}')" \
  --platform linux/amd64 -t wsim-engine:ns-3.43-amd64 --load
```

On a host whose Docker has no `buildx` component (`docker buildx version` fails), use the legacy
builder and name both architectures yourself: BuildKit supplies them, the legacy builder does not.
Without `TARGETARCH` the build compiles everything and then fails when it exports the capability
manifest:

```sh
docker build --build-arg TARGETARCH=amd64 --build-arg BUILDARCH=amd64 \
  -t wsim-engine:ns-3.43-amd64 engine/
```

Build arguments:

| Argument | Default | Meaning |
| --- | --- | --- |
| `WSIM_WITH_NS3` | `ON` | `OFF` skips the ns-3 baseline and builds the dependency-free runtime alone: minutes instead of about ten, on the same builder. |
| `WSIM_WITH_PARQUET` | `OFF` | `ON` adds native Parquet reading (Apache Arrow's own repository serves `linux/amd64` only), and with it the adapter needs no JSON-lines mirror. |
| `BUILDARCH` | — | Architecture of the building host; recorded as the label `io.wsim.buildarch`. |
| `TARGETARCH` | (BuildKit) | `linux/arm64` or `linux/amd64`; recorded as `io.wsim.targetarch` and reported by the engine's manifest. With the legacy builder pass it explicitly. |
| `NS3_VERSION`, `NS3_SHA256`, `NS3_SOURCE_URL` | `ns-3.43`, its checksum, its release archive | The ns-3 baseline. The archive is checked against the checksum before anything is built from it. |

The image contains only the engine, its shared libraries and its manifest, and runs as the
non-root user `wsim` (uid 10001). It is given a run through three bind mounts, which the adapter
creates: `/wsim/plan` and `/wsim/ir` read-only, `/wsim/out` writable.

Without ns-3 the engine is a *standalone scaffold*: it exercises every contract — the
`ModelFactory`, the IR readers, the dual graph, the adjudication chain, the control protocol —
but its physics is a placeholder. Every result it writes says so in `warnings`, and
`--version` reports `"runtime": "standalone-scaffold"`.

## The Engine Capability Manifest

`--export-manifest` prints what this engine build provides: its Engine Primitives with their
parameter schemas, the Control Knobs it implements, the observables a policy can read, and the
Materialized IR versions it understands. `capability_manifest.json` in this directory is that
output for the reference build. It is no hand-written copy: the image build exports the
manifest from the engine it just built and compares the two, so the engine's capabilities and
the manifest the Python side compiles against cannot drift apart.

The manifest is derived from the `ModelFactory` registry, so adding an Engine Primitive is
adding one `WSIM_ENGINE_PRIMITIVE` registration next to its model class, in its own translation
unit. Nothing in `main.cpp`, the manifest exporter or the runtime changes.

## A run

```sh
wsim_engine --run --plan build_plan.json --seed 42 --out-dir out/
```

The plan is the `BuildPlan` the Scenario Compiler produced, as canonical JSON. Before it runs
anything the engine recomputes `build_plan_digest` over the plan and refuses a plan that does
not hash to the digest it was compiled with.

`--ir-dir` names a directory holding the run's Materialized IR:

```
ir/ir_map.json     one entry per artifact: ir_id, kind, ir_schema_version, artifact_sha256,
                   and the file names below (relative to this directory)
ir/NNNN.parquet    the canonical file; its sha256 is artifact_sha256
ir/NNNN.jsonl      the same rows as JSON lines, when a mirror was supplied
```

Every canonical file is checked against its declared digest before anything is decoded, so a
truncated or tampered artifact never reaches the simulation.

The engine writes `out/run_result.json`: the outcome (`metrics_summary`, `packet_records`,
`termination_reason`, `warnings`), the `build_plan_digest` and `seed` it belongs to, and a
description of the engine build. A run too large for inline records may put them in a Parquet
trace named by `packet_trace` instead.

## The control protocol

With `--serve` the engine does not run to completion. It stays up and answers JSON-line
commands on stdin, one JSON object per line on stdout, which is how the Python side drives it in
tick-batched steps (ADR-0009) — reading views and handing over Control Knob commits between
steps, without any per-packet callback into Python:

```
engine -> adapter   {"event": "ready", "protocol": "wsim-engine-control/1", ...}
adapter -> engine   {"id": 1, "command": "step_until", "target_time_s": 0.5}
engine -> adapter   {"id": 1, "ok": true, "sim_time_s": 0.5, "finished": false}
adapter -> engine   {"id": 2, "command": "snapshot", "target_ids": ["node:a"]}
engine -> adapter   {"id": 2, "ok": true, "sim_time_s": 0.5, "views": {"node:a": {...}}}
adapter -> engine   {"id": 3, "command": "apply_knob", "commit": { ScheduledKnobCommit }}
engine -> adapter   {"id": 3, "ok": true, "applied": true, "effective_at_s": 0.5}
adapter -> engine   {"id": 4, "command": "collect"}
engine -> adapter   {"id": 4, "ok": true, "result_path": "run_result.json", ...}
adapter -> engine   {"id": 5, "command": "close"}
engine -> adapter   {"id": 5, "ok": true}
```

| Command | Request members | Answer |
| --- | --- | --- |
| `step_until` | `target_time_s` | `sim_time_s`, `finished` |
| `snapshot` | `target_ids` | `sim_time_s`, `views` (a `SimViewSnapshot` per target) |
| `apply_knob` | `commit` | `applied`, `effective_at_s`, `sim_time_s` |
| `collect` | — | `result_path`, `sim_time_s`, `finished` |
| `close` | — | — |

A command the engine refuses is answered, not fatal: `{"id": ..., "ok": false, "error": {"code",
"message", "details"}}`, and the engine keeps serving. The codes are `ENGINE_VALIDATION_ERROR`
(the request breaks a contract), `ENGINE_STATE_ERROR` (it conflicts with the engine's state, such
as stepping backwards), `ENGINE_UNSUPPORTED` (this build cannot serve it) and
`ENGINE_INTERNAL_ERROR`.

## Layout

```
CMakeLists.txt            the CMake project (options above, the engine, its self-tests)
Dockerfile                the multi-arch image
capability_manifest.json  the Engine Capability Manifest of the reference build
src/
  model_factory.*         the registry of Engine Primitives
  primitives/             the built-in primitives, one file per domain
  capability_manifest.*   the manifest exporter
  ir_readers.*            Materialized IR column contracts, validation and typed readers
  ir_lookups.*            the four readers: antenna gain grid, channel trace, PER table, events
  ir_loader.*, ir_decoders.*   loading a run's IR directory; the JSON-lines decoder
  dual_graph.*             Logical Links and Interference Coupling, pruned independently
  adjudication.*           the Unified Per-Packet Adjudication Chain
  simulation*.cpp          the discrete-event runtime: events, Control Knob commits, views
  control.*                the JSON-line control protocol
  ns3/                     the ns-3-backed runtime (WSIM_WITH_NS3)
  parquet/                 the Arrow/Parquet Materialized IR decoder (WSIM_WITH_PARQUET)
tests/                    the engine's C++ self-tests
```

### The dual graph

Two graphs describe a scenario and are built independently (ADR-0004). `LogicalGraph` holds the
`Logical Link` graph — the planned communication relationships used for routing and relay.
`InterferenceCouplingGraph` holds the physical couplings: every transmitter, communication radio
or jammer, that can raise the interference at a receiver above the pruning threshold. The
coupling pruner takes no `Logical Link` as input, so a co-channel transmitter that shares no
link with a receiver — a jammer, or a node in another subnet — still enters SINR adjudication.

### The adjudication chain

Every reception decision is made by `UnifiedPerPacketAdjudicationChain` and nowhere else: MAC
gates, then channel authority, antenna gain, interference superposition, chunked SINR / EESM,
header synchronization, PER lookup and CRC. A verdict reporting a failure can only be created by
the chain, and MAC/topology failures and PHY failures are separate enumerations, so the two
classes of failure reason can never be confused.

The chain enforces the channel authority contract at run time as well as at compile time
(ADR-0006): a `MEASURED_LOSS_TRACE` receiver is never adjudicated behind a synthetic propagation
model (the loss would be counted twice), and interference is superposed on a
`MEASURED_SINR_TRACE` sample only when the sample carries the reference signal power and the
noise-plus-interference the superposition needs.
