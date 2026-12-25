# Wireless Simulation Platform

A Python-first wireless communication simulation platform whose `Simulation Engine` is written in Python by default, enabling heterogeneous multi-node network simulation and `Digital Twin`s driven by Python plugins and versioned real-world collected data assets.

## Language

### Simulation Core

**Simulation Engine (仿真底座)**:
The platform's discrete-event engine, reached through one seam and declared by its `Engine Capability Manifest`: dual-graph topology, per-packet adjudication, baseline MAC skeletons, and the Control Knob commit contract. Its default implementation is written in Python (`wsim.engine_ref`).
_Avoid_: Simulator script, backend core, ns-3 engine

**Engine Backend (引擎后端)**:
One of the two implementations the `Simulation Engine` is run by: the Python engine, the default, which needs nothing compiled, or the containerized `ns-3 + 5G-LENA` engine. Both are reached through the same seam and publish an `Engine Capability Manifest` of the same form.
_Avoid_: Engine type, engine flavour, simulator, backend (alone)

**Engine Primitive (引擎原语)**:
A built-in, schema-validated simulation model (such as a MAC protocol, propagation model, antenna, traffic source, or fault rule) registered inside the `Simulation Engine` and selected declaratively by configuration.
_Avoid_: Hardcoded model, magic string

**Engine Capability Manifest (引擎能力清单)**:
A versioned, machine-readable declaration published by a `Simulation Engine` build listing its available `Engine Primitive` schemas, observable state fields, and `Control Knob` definitions.
_Avoid_: Hand-written schema, engine docs

**Control Knob (控制旋钮)**:
A writable parameter declared in the `Engine Capability Manifest` together with its value bounds, atomic application boundary, and affected topology or interference graphs.
_Avoid_: Raw setter, direct C++ mutation

**Unified Per-Packet Adjudication Chain (唯一逐包判决链)**:
The single authoritative reception pipeline—propagation → antenna gain → interference PSD superposition → chunked SINR/EESM → PER lookup → CRC outcome—through which every packet decision must pass.
_Avoid_: Drop model, topology link check, MAC packet drop

**Heterogeneous Node (异构节点)**:
A simulated communication entity whose role, mobility, antenna, RF capability, transmit power, frequency band, or protocol assignment may differ from other nodes in the same scenario.
_Avoid_: Generic node, uniform peer

**Logical Link (逻辑链路)**:
A planned or active communication relationship between two radio interfaces for access, routing, or relay; distinct from physical interference coupling.
_Avoid_: Channel, physical edge

**Interference Coupling (干扰耦合)**:
A physical co-channel spectrum interaction between any transmitting entity (communication node or jammer) and a receiving radio interface whose received power exceeds the interference pruning threshold, regardless of whether a `Logical Link` exists between them.
_Avoid_: Logical edge, neighbor interference

**Node Profile (节点画像)**:
A reusable specification describing a heterogeneous node's role, mobility class, fault rules, and composed set of `RadioInterface` definitions.
_Avoid_: Node template, hardware type

**Radio Interface (射频接口)**:
An independent RF transceiver endpoint mounted on a node, owning its frequency band, antenna, power, protocol assignment, and channel authority mode; a single node may mount multiple interfaces.
_Avoid_: Port, NIC, channel

**Control Policy Plugin (控制策略插件)**:
A `Python Plugin` invoked synchronously in batched low-frequency decision points (periodic intervals, frame boundaries, or cooldown-guarded events) with frozen virtual time, deterministic RNG, and recorded I/O.
_Avoid_: Packet callback, agent script

**Channel Authority Mode (信道权威模式)**:
The mutually exclusive source-of-truth contract bound to a `Radio Interface` or link (`PHYSICAL_MODEL`, `MEASURED_LOSS_TRACE`, or `MEASURED_SINR_TRACE`) that prevents double-counting attenuation or interference.
_Avoid_: Channel override, mixed mode

**Control Stage (控制阶段)**:
A named, ordered phase in an extensible control DAG governing execution order when multiple `Control Policy Plugin` instances fire at the same virtual timestamp.
_Avoid_: Priority number, fixed stage enum, callback order

**Control Scope (控制作用域)**:
The explicit set of target entities (nodes, `Radio Interface` instances, subnets, or roles) over which a `Control Policy Plugin` holds read or write authority, resolved at compile time to enforce non-overlapping single-writer ownership.
_Avoid_: Global ownership, implicit target

**Control Blackboard (控制黑板)**:
A scoped, schema-validated, single-writer data store through which upstream `Control Policy Plugin` stages pass custom intermediate outputs to downstream stages in the control DAG without modifying the `Simulation Engine`.
_Avoid_: Global variable, shared mutable state

**Binding Map (资产绑定映射)**:
The explicit translation mapping raw field-device IDs and real-world timestamps inside a `Collected Data Asset` onto canonical scenario `node_id`, `interface_id`, and simulation epoch.
_Avoid_: ID alias, implicit join

### Plugins & Data

**Python Plugin (Python 插件)**:
A versioned Python extension module conforming to the platform contract that performs collected-data adaptation, build-time model or scenario materialization, low-frequency runtime control policy, or post-run metric analysis.
_Avoid_: Script patch, C++ plugin, hook script

**Materialized Plugin (编译期物化插件)**:
A `Python Plugin` executed during `BuildPlan` compilation to generate static `Materialized IR` artifacts (such as custom antenna patterns, propagation traces, PER curves, traffic flows, or fault/jammer schedules) consumed at native speed by the `Simulation Engine`.
_Avoid_: Runtime hook, per-packet callback

**Materialized IR (物化中间表)**:
A versioned, engine-readable static table or discrete event stream (antenna gain grid, channel/interference tensor, PER lookup table, or event stream) produced during compilation and consumed at native speed by the `Simulation Engine`.
_Avoid_: Custom plugin file, raw dump

**Collected Data Asset (真实采集数据资产)**:
An immutable, versioned, schema-validated offline dataset derived from real-world measurements (trajectories/attitudes, link SNR/fading traces, interference PSD/spectrograms, or PER/BLER calibration tables) identified by content digest.
_Avoid_: Raw log, CSV dump, live feed

### Scenarios & Reproducibility

**ScenarioSpec (场景规格)**:
The declarative definition of what to simulate: environment, heterogeneous nodes, mobility, RF profiles, active links, traffic flows, interference, faults, collected data asset bindings, `Plugin Binding` instances, and output levels.
_Avoid_: Config file, input YAML

**Scenario Preset (想定组合包)**:
A reusable, versioned declarative bundle of `Node Profile` definitions, model configurations, `Plugin Binding` instances, and default analyzers composed into a `ScenarioSpec`.
_Avoid_: Copy-paste YAML, script template

**Plugin Binding (插件绑定实例)**:
A named instantiation of a `Python Plugin` within a `ScenarioSpec`, pairing a locked plugin version with validated parameters, a `Control Scope`, and an optional trigger policy.
_Avoid_: Plugin reference, global hook

**ExperimentSpec (试验规格)**:
The declarative definition of how to execute a campaign over one or more scenarios: parameter sweeps, random-seed repetitions, baselines, and concurrency settings.
_Avoid_: Batch job, sweep script

**BuildPlan (构建计划)**:
The deterministic, serializable execution blueprint compiled from a `ScenarioSpec`, `Engine Capability Manifest`, locked plugins, `Collected Data Asset` records, and `Materialized IR` digests, specifying assembly order, scoped ownership, and scheduling rules.
_Avoid_: Runtime state, execution graph

**RunManifest (运行清单)**:
The immutable provenance record of a single simulation run capturing engine and hardware digests, locked Python plugins, data and `Materialized IR` digests, RNG streams, configuration hash, replay mode, termination reason, and artifact checksums.
_Avoid_: Log summary, metadata blob

### Digital Twin

**Digital Twin (数字孪生)**:
The working counterpart of a wireless site, in five parts: the `Live Site` or planned venue (the physical entity), its `Twin Venue` and the `Run`s made of it (the virtual entity), the data both yield (twin data), the analyses and recommendations drawn from them (twin services), and the channels that carry measurements in and results out (the connections).
_Avoid_: Mirror model, replica, virtual scene, digital shadow

**Live Site (现场)**:
The real equipment at a real venue, base stations and terminals among it, that a `Digital Twin` reflects and never commands: it is read, and what belongs to it may not be changed.
_Avoid_: Field device (for the whole site), production network, real node, physical world

**Twin Venue (孪生场所)**:
A versioned document that describes a place to simulate, on its own: its bounds, the obstacles and scenery standing in it, the routes through it, and the boundary of its `Live Site`. It is apart from the `ScenarioSpec`, which says what communicates in that place.
_Avoid_: Scene, map, 3D model, world, scenario file

**Base Station (基站)**:
A `Heterogeneous Node` of role `GATEWAY` or `RELAY` that carries a cell, through which `Terminal Node`s access the network.
_Avoid_: gNB, eNB, Node B, access point, cell (for the node)

**Terminal Node (终端节点)**:
A `Heterogeneous Node` of role `TERMINAL`: the simulated device that traffic starts from or ends at, whether a handset, a vehicle, a camera, a robot or a drone. A terminal is never a `User`, whatever a subject's own vocabulary calls it.
_Avoid_: User, subscriber, UE, end device, mobile station

**Serving Base Station (服务基站)**:
The one `Base Station` through which a `Terminal Node`'s access traffic passes at a given virtual time, until a `Cell Handover` moves the terminal to another.
_Avoid_: Parent node, anchor, attached station, serving cell (for the node)

**Cell Handover (小区切换)**:
The transfer of a `Terminal Node` from one `Serving Base Station` to another at a virtual time, decided by a `Control Policy Plugin` from the terminal's measurements of its neighbouring stations.
_Avoid_: Handoff, roaming, reassociation, cell reselection

**Physical Resource Block (物理资源块)**:
The unit of bandwidth into which a `Base Station` divides its band when it allocates resources for one slot: a block of subcarriers for the length of that slot.
_Avoid_: Resource block (alone), RB, resource unit, subcarrier group, load (for a count of them)

**Effective Throughput (有效吞吐量)**:
The rate at which a node or a network delivers data that arrives intact at its final destination, counted over a period: throughput with what was lost or sent again left out.
_Avoid_: Goodput, throughput (alone), raw throughput, data rate, bandwidth

**Coverage Field (覆盖场)**:
The value a propagation quantity takes at every point of a grid over a `Twin Venue`, such as the reference-signal power a terminal would receive there. A field is computed by a `Materialized Plugin` (the built-in ray caster, or Sionna RT where it is installed), or imported, and may be calibrated against a measurement.
_Avoid_: Heatmap (its drawing), signal map, propagation map, RSSI map, radio environment

**Realtime Event (实时事件)**:
One report from a collector, in one of five kinds: where a thing is, what it measured, how its links stand, a fault or a jammer, or the state of a node. It carries the collector's own name for the thing and the time the report is of.
_Avoid_: Sample, reading, tick, telemetry point, message

**Realtime Ingest (实时数据接入)**:
The service that takes `Realtime Event`s in from a `Live Site` or a replay, binds each one to a node of the scenario, and marks it live, stale, future or rejected.
_Avoid_: Live feed, telemetry stream, live sync, WebSocket pipe, data feed

**Twin Snapshot (孪生快照)**:
The saved state of a twin session at one virtual time: its scene, the moment of the playback, and the view and parameters as they stood, kept to be restored or downloaded later. It is a view of a session, and not a checkpoint of the `Simulation Engine`.
_Avoid_: Save file, screenshot, view state, checkpoint

### Control Plane

**Remote Job Gateway (远程作业网关)**:
The single authority of a compute host through which scenarios are submitted and their results are read; no other component opens the host's authoritative store.
_Avoid_: API server, backend, web server

**Run (运行)**:
One execution of a `ScenarioSpec`, producing one `RunManifest`.
_Avoid_: Task, simulation instance

**Experiment (试验)**:
One execution of an `ExperimentSpec`, comprising every `Run` its parameter sweep and seed list call for.
_Avoid_: Campaign, batch, sweep job

**Job (作业)**:
A unit of work accepted by the `Remote Job Gateway` and performed on the compute host: one `Run`, one `Experiment`, or the reproduction of a `Run`.
_Avoid_: Request, submission, task

**User (用户)**:
An identified person who submits `Jobs` through the `Remote Job Gateway` and sees only the `Experiments`, `Runs` and `Jobs` they submitted themselves. A simulated terminal is never a `User`, whatever a subject's own vocabulary calls it: it is a `Terminal Node`.
_Avoid_: Account, login, operator

**Administrator (管理员)**:
A `User` who may also create and disable `User`s, grant the administrator role and read every `Audit Record`; records of `Experiments`, `Runs` and `Jobs` are never deleted by anyone.
_Avoid_: Superuser, root, owner

**Audit Record (审计记录)**:
An append-only record of who performed which security-relevant action, and when: signing in, submitting a `Job`, changing a `User`, importing a `Collected Data Asset`. No one, including an `Administrator`, may alter or remove one.
_Avoid_: Log, history, activity stream

**Web Console (网页控制台)**:
The browser interface through which a `User` authors scenarios, submits `Jobs` and inspects their results, served by the `Remote Job Gateway`.
_Avoid_: Dashboard, portal, front end, web UI
