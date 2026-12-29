# Agent workflows over MCP

How to connect an AI agent to the wireless simulation platform, what the server offers it, what
every agent should expect from an answer, and three workflows to start from. The words are those
of [GLOSSARY.md](../../GLOSSARY.md): a `User` is the person signed in, a `Job` is the unit of work
the `Remote Job Gateway` performs, and a `Run` is one execution of a `ScenarioSpec`.

The server lives in `wsim/mcp/`. It speaks JSON-RPC 2.0 as the Model Context Protocol (MCP)
defines it, in the protocol versions `2025-03-26` and `2024-11-05`, over two transports: `stdio`
and Streamable HTTP. It adds no dependency to the platform, and it makes every call as the `User`
whose credentials came with it.

## Connect

### Over stdio

Run the server as a child process of the MCP client, on the compute host:

```sh
wsim mcp serve --transport stdio
```

- **The token.** The server identifies the `User` by an access token: the value of
  `$WSIM_GATEWAY_TOKEN`, or the one `--token` names. A `User` makes access tokens on the
  access-token page of the Web Console, and `wsim gateway create-administrator` prints one for the
  first `Administrator`. The server refuses to serve without a token, or with one that identifies
  nobody: no call is ever answered for an anonymous caller.
- **stdin and stdout.** The client writes one JSON-RPC 2.0 message per line to the server's stdin,
  and the server writes one response per line to stdout. **Nothing but JSON-RPC frames may be
  written to stdout**: a client parses every line of it, and one line of anything else breaks the
  connection. Anything wrapped around the server must keep its own output off stdout.
- **stderr.** Logs and diagnostics go to stderr and nowhere else. Send stderr to a file when a
  client is troubled by it; never fold it into stdout.
- **Notifications.** A notification, such as `notifications/initialized`, is never answered, and
  the client must not wait for a response to one.

Most MCP clients take a server over stdio from a configuration of this shape:

```json
{
  "mcpServers": {
    "wsim": {
      "command": "wsim",
      "args": ["mcp", "serve", "--transport", "stdio"],
      "env": {"WSIM_GATEWAY_TOKEN": "<access token>"}
    }
  }
}
```

### Over Streamable HTTP

An agent that is not on the compute host reaches the gateway over Streamable HTTP. The gateway
serves `/mcp` on the origin where it serves the Web Console, and only over HTTPS.

| Request | What it does |
| --- | --- |
| `POST /mcp` | Carries one JSON-RPC message. The first request of a session is `initialize`. |
| `GET /mcp` | Opens no stream. Answered with `405 Method Not Allowed` and `Allow: POST, DELETE`: this server sends no messages of its own. |
| `DELETE /mcp` | Ends the session. |

Send `Content-Type: application/json` with every `POST`. The answer is one JSON message with
`Content-Type: application/json`, or `202` with an empty body for a notification, which nothing
answers. This server does not send Server-Sent Events: `text/event-stream` is not required in
`Accept`, and is never the content type of an answer.

**The session.** The response to `initialize` may carry an `Mcp-Session-Id` header. Send its value
back as the `Mcp-Session-Id` header of every later request of that session, `DELETE` included.
**A session belongs to the `User` who opened it, and to nobody else.** The `User` is read from the
credentials of each request, and a session is served only to its owner: another `User` who sends
its `Mcp-Session-Id`, an `Administrator` included, is answered with `404`, exactly as they are for
an id that was never issued, and nothing in the answer says whether the session exists or whose it
is. An `Administrator` reads what belongs to every `User` through tool calls (see *Every call is
made as one User* below), and still opens a session of their own. A request for a session the
server no longer knows is answered with `404`: begin again with `initialize`.

**Who is calling.** Every request identifies the `User` in one of two ways:

- **An access token**, sent as `Authorization: Bearer <token>`. This is for agents and scripts.
- **The session cookie of the Web Console** (`wsim_session`), which only the console's own pages
  hold. A `POST` or a `DELETE` that relies on the cookie must also carry the `X-CSRF-Token`
  header, which only the console's own pages send; without it the request is a `403`.

A request that carries no credentials, or credentials that identify nobody, is a `401`.

### The protocol in short

| Method | What it does |
| --- | --- |
| `initialize` | The first request of a connection. Negotiates the protocol version and names the server. |
| `notifications/initialized` | Sent by the client after `initialize`. A notification, which nothing answers. |
| `ping` | Checks that the connection is alive. Answered with an empty result. |
| `tools/list` | The 45 tools, each with its description, its input schema and its annotations. |
| `tools/call` | Calls one tool with an object of arguments. |
| `prompts/list` | The 4 prompts, each with its arguments. |
| `prompts/get` | Renders one prompt from its arguments. |

A protocol version the server does not speak is answered in `2025-03-26`.

A tool answers with its payload twice, so that a model can read it and a client can parse it:

```json
{
  "content": [{"type": "text", "text": "{\"job_id\":\"job-7\",\"status\":\"pending\"}"}],
  "structuredContent": {"job_id": "job-7", "status": "pending"},
  "isError": false
}
```

`structuredContent` is the payload itself, and `content[0].text` the same object as JSON text.
Read one of them.

## What the server offers

Every tool reads its arguments the same way. An argument marked `?` below may be left out, and one
sent as `null` counts as one that was left out. Where `tools/list` shows `readOnlyHint: true`, the
tool changes nothing, and a client may call it without asking its `User` each time.

### Discovery and scene tools (11)

What an agent asks before it runs anything, and how it stores a `Twin Venue` or a scene. Each tool
is a thin adapter over what the gateway does over HTTP, and refuses what the gateway refuses.

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `host_capabilities` | none | How busy the host is, which `Engine Backend`s can run here, the tracers, the compute backend of the tensor kernels and the `Scenario Preset`s registered. |
| `list_primitives` | `category?`, `include_schemas?` | The `Engine Primitive`s of the `Engine Capability Manifest`: id, category, version and parameter names; with `include_schemas` the full parameter schemas, which make the answer several times larger. |
| `list_venues` | `venue_id?`, `kind?` | The `Twin Venue`s the `User` may see, each with its id, version, name, kind and content digest. |
| `list_constellations` | `ref?` | The `Constellation`s the platform ships, each as a summary; with `ref`, one of them in full. |
| `list_plugins` | `kind?` | The `Python Plugin`s a `ScenarioSpec` may bind on this host, each with the schema of its parameters, and the algorithm benchmarks. |
| `list_scenes` | `venue_id?`, `venue_version?` | The scenes saved in the scene library that the `User` may see. |
| `inspect_scene` | `bundle_id`, or `venue_id` with `version`, or both | A saved scene, one version of a `Twin Venue`, or both, read in full. |
| `save_venue` | `venue` | Stores one version of a `Twin Venue` for the `User`. A version already stored is never replaced. |
| `save_scene` | `bundle` | Saves a scene to the scene library for the `User`. |
| `validate_scene` | `scenario`, `engine_backend?`, `no_cache?` | Compiles one `ScenarioSpec` without running it: the preview `BuildPlan`, or the error that stopped it. |
| `edit_scene` | `session_id`, `mode?`, `edit?`, `edit_seq?` | Estimates an edit of a `Twin` session's scene, takes the edit and queues its exact recomputation, or reports how that recomputation stands. |

### Simulation, coverage and analysis tools (11)

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `compute_coverage` | `venue_id`, `grid`, `session_id?`, `bundle_id?` | A `Coverage Field` over a rectangular grid on a `Twin Venue`: an estimate by a link budget, which says how far it may be trusted. |
| `submit_simulation` | `scenario`, `idempotency_key?`, `engine_backend?`, `venue_ref?`, `window_ms?`, `no_cache?` | Admits one `ScenarioSpec` to run as a `Job`, and answers at once with the `Job`. |
| `submit_experiment` | `experiment`, and the same optional arguments | Admits an `ExperimentSpec` to run as one `Job`, and answers at once with the `Job`. |
| `job_status` | `job_id` | The state of a `Job`: its status, what it made, its error code and its result. |
| `wait_for_job` | `job_id`, `timeout_s?`, `poll_interval_s?` | Waits for a `Job` to end, for at most `timeout_s` seconds, and answers with the `Job` as it last stood. |
| `calibrate_field` | `request` | Fits a `Coverage Field` to a measured walk the `Twin Venue` ships and corrects it: the `Calibration`, with its `Hold-out Error`. |
| `compare_runs` | `run_ids`, `baseline_run_id?` | The metrics of every `Run` named, and how far each of them moved from the baseline's. |
| `recommend_stations` | `request` | Which `Base Station`s of a `Twin` session's scene may be switched off, best first, so that the scene stays covered. An estimate, and not the result of a `Run`. |
| `playback_query` | `run_id`, `mode?`, `from_idx?`, `limit?`, `window_idx?`, `node_id?`, `window_ms?` | A finished `Run` for its playback, in one of three tiers: `meta`, `frames` or `detail`. |
| `realtime_status` | `stream_id?` | The realtime streams through which a `Live Site` reports to the platform: every stream the `User` may read with its counts, or one stream with its snapshot. |
| `open_in_viewport` | `kind`, `target_id`, `version?`, `window_idx?`, `preset?`, `follow_node_id?`, `autoplay?`, `loop?`, `panel?`, `pip?` | The link that opens a `Run`, a scene, a `Twin Venue` or a `Constellation` in the Web Console. The last six arguments say how the console is to open it — the view, the node to follow, whether the playback plays at once and starts again at its end, the panel to open beside it, and whether to open the small picture-in-picture view — and each is carried in the link only where it is sent. |

### Real-scene tools (5)

What an agent uses to start from a place of the `User`'s own instead of from what the platform
ships. `import_venue`, `assemble_scene` and `map_walk_csv` take a document as text and answer
with a document: nothing is fetched, nothing is read from a file of the host, and nothing is
stored. `content` is always the document itself, of at most 4 MiB, and never a path.

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `import_venue` | `content`, `venue_id`, `name`, `fmt?`, `version?`, `kind?`, `origin?`, `default_height_m?`, `height_datum?`, `seed?` | A `Twin Venue` made from a GeoJSON or an OSM XML document: its polygons as obstacles and its lines as routes, in metres east and north of `origin`. |
| `assemble_scene` | `venue`, `bundle_id`, `name`, `template?`, `description?`, `duration_s?`, `num_gateways?`, `num_terminals?`, `band_center_hz?`, `bandwidth_hz?`, `tx_power_dbm?`, `rate_pps?`, `enable_handover?`, `policy_params?`, `seed?` | A scene laid out in a `Twin Venue` by a template, `campus_grid`, `indoor_office` or `corridor_handover`: its gateways, terminals, `Logical Link` s, traffic and the A3 handover policy, and the `ScenarioSpec` that runs it. |
| `map_walk_csv` | `content`, `stream_id?`, `column_map?`, `node_id_map?`, `origin_lon_lat?`, `default_object_id?`, `default_dst_node_id?`, `default_height_m?`, `time_origin_iso?`, `source_note?` | A measured walk made from the CSV of a walk test, of at most 2500 readings: its readings as a realtime batch, the `Binding Map` of the collector's ids, and one link row for each reading. |
| `create_twin_session` | `bundle`, `engine_backend?`, `window_ms?` | A `Twin` session opened on a scene for the `User`: its `session_id`, its `Engine Backend` and its statistics windows. It is the one tool of the five that changes what is stored. |
| `experiment_detail` | `experiment_id` | One `Experiment` with its variants: for each, the `Run` it made, how it ended and what it measured. |

An answer too large for the context budget is cut back as described below. A scene of many
gateways and terminals, or a walk of many readings, may be: assemble again with fewer, or map a
shorter CSV.

### Execution, analysis, GPU compute and administration tools (6)

What an agent uses to find the `Run`s and `Job`s it made and read them, to ask why a metric
moved, to run the compute kernels directly, and to read the compute host and its scheduler.
Five of the six take an `action` naming one of several things they do; in `tools/list`, the
description of each argument says which actions read it. `algorithm_lab`, `gpu_compute_kernel`
and `manage_gpu_host` change nothing.

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `manage_run` | `action`, `run_id?`, `job_id?`, `trace_id?`, `limit?`, `before?`, `status?`, `window_ms?`, `from_idx?`, `window_idx?`, `node_id?`, `format?`, `limit_frames?`, `replay_mode?`, `submitted_host?`, `idempotency_key?` | The signed-in `User`'s runs, jobs and `Experiment`s, and what they made. `list_runs`, `list_jobs` and `list_experiments` list them newest first, a page at a time; `get_run` and `get_metrics` read one `Run`, its manifest, its metrics and the reports of its analyzers; `playback_meta`, `playback_frames` and `playback_detail` read a `Run` for its playback in the three tiers `playback_query` reads; `export_run` writes its playback as CSV or JSON text; `pipeline_events` reads the call records a `Job` left through the pipeline; `reproduce` submits the `Job` that runs a succeeded `Run` again, and answers at once with it. |
| `run_analysis` | `action`, `request?`, `run_id?`, `metric?`, `node_id?`, `window_idx?`, `baseline_run_id?`, `source?`, `limit?`, `offset?` | One analysis the gateway makes. `coverage_delta`: a `Coverage Field` against the baseline it was set from, in dB at every point of their grid. `correlation`: why a metric of a `Run` moved against a baseline `Run`. `recommend_stations`: which `Base Station`s of a `Twin` session's scene to leave on, best first — an estimate, which never offers a station of the `Live Site`. `data_dictionary`: the fields of every kind of data a `Run` leaves, a page at a time. |
| `algorithm_lab` | `action`, `algorithm_id?`, `algorithm_ids?`, `inputs?`, `params?` | The algorithms the platform benchmarks against one another. `list` names every algorithm with the schema of its parameters; `run` runs one on one input; `compare` runs several on one input with one set of parameters, each result beside the others. An input names the data of a finished `Run`, of a `Twin Venue` or of an archived curve asset; where none is named, an algorithm runs on its own modelled data. Nothing is stored. |
| `gpu_compute_kernel` | `kernel`, `operation?`, `compute_backend?`, and the arguments the kernel named takes (below) | One compute kernel over the arrays sent, on the compute backend named, answering with its arrays as lists of numbers. An answer holds at most 2000 values over all its arrays; a call that would make more is refused (400). Nothing is stored. |
| `manage_scheduler` | `action`, `max_job_workers?`, `paused?` | For an `Administrator` alone; any other `User` is answered `403`. `status`: how many `Job`s may run at once, whether the scheduler is paused, how many `Job`s are pending and running, and how the GPU worker slots are used. `control`: sets `max_job_workers` or `paused`. `diagnostic_step`: queues the smallest `Job` there is, to see the pipeline whole. |
| `manage_gpu_host` | `action` | What the compute host is and holds. `health`: its architecture, its GPU where it has one, and how many GPU worker slots it lends. `host_status`: how busy it is. `engine_backends`: which `Engine Backend`s this host can run. `capabilities`: the `Engine Capability Manifest` of its engine. `list_presets`: the `Scenario Preset`s registered on it. `list_constellations`: the `Constellation`s the platform ships. |

The arguments each kernel of `gpu_compute_kernel` takes, beside `kernel` and `compute_backend`:

- `link_budget`: `distance_m`, `freq_hz`, `tx_power_dbm`, `tx_gain_db`, `rx_gain_db`,
  `bandwidth_hz`, `noise_figure_db`, `extra_loss_db`, `interference_dbm`, `exponent`,
  `reference_distance_m`.
- `monte_carlo`: `mean_sinr_db`, `shadowing_std_db`, `num_trials`, `outage_threshold_db`, `seed`.
- `coverage`: `grid_xy_m`, `station_pos_m`, `station_tx_power_dbm`, `station_freq_hz`,
  `station_tx_gain_db`, `grid_height_m`, `bandwidth_hz`, `noise_figure_db`, `exponent`.
- `doppler`: `tx_pos_m`, `tx_vel_mps`, `rx_pos_m`, `rx_vel_mps`, `carrier_freq_hz`.
- `coupling`, which takes `operation` to name one of four things. `pairwise_geometry` takes
  `source_positions_m` and `receiver_positions_m`; `band_overlap` takes `src_centers_hz`,
  `src_bandwidths_hz`, `dst_centers_hz` and `dst_bandwidths_hz`; `in_band_power` takes
  `tx_psd_dbm_hz`, `coupling_db`, `rx_gain_db` and `overlap_hz`; `prune_mask` takes those with
  `noise_dbm`, `candidate`, `distance_m`, `min_i_over_n_db`, `min_rx_interference_dbm` and
  `max_distance_m`, and prunes by physics alone, never by the `Logical Link` graph.
- `ray_aabb`: `ray_starts_m`, `ray_ends_m`, `aabbs`.
- `orbit_visibility`, which takes `operation` to name one of three things. `walker_positions`
  takes `orbits` and `sim_time_s`; `visibility_matrix` takes `ground_positions_m`,
  `satellite_positions_m` and `min_elevation_deg`; `inter_satellite_los` takes `positions_m`.

### Modeling, calibration, satellite and electronic-warfare tools (7)

What an agent uses to bring the readings of a walk test to a `Twin Venue`, to keep the snapshots
and the vocabularies of the platform, and to compute what the engine's satellite and
electronic-warfare modules give. `steer_satellite_beam` and `ew_terrain_compute` read nothing of
the gateway and change nothing: each computes from its arguments alone, and the same arguments
always give the same answer.

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `attach_measured_walk` | `venue_id`, `version`, `new_version`, `csv_text?`, `raw_csv?`, `field_id?`, `name?`, `stream_id?`, `column_map?`, `node_id_map?`, `origin_lon_lat?`, `default_object_id?`, `default_dst_node_id?`, `default_height_m?`, `time_origin_iso?`, `source_note?` | The readings of a walk test attached to a `Twin Venue`, as a measured walk that a new version of the venue ships — the walk `calibrate_field` fits a `Coverage Field` to. The CSV is mapped as `map_walk_csv` maps it, and is sent as `csv_text` or as `raw_csv`, never as a path. The venue must be one the `User` may add a version to, and a version already stored is never replaced. |
| `manage_snapshot` | `action`, `session_id?`, `snapshot_id?`, `name?`, `sim_time_s?`, `run_id?`, `state?` | The `Twin Snapshot`s of a `Twin` session. `save` takes one; `list` answers them in virtual-time order; `get` and `delete` read and remove one by `snapshot_id`. Only the signed-in `User`'s own sessions and snapshots are found. |
| `restore_site` | `session_id` | Puts the `Live Site` of a session's scene back as the venue's factory default has it, and says whether it was already there. |
| `upload_gltf` | `action`, `data_base64?`, `filename?`, `sha256?` | A glTF 2.0 appearance model. `upload` stores the bytes sent as Base64 text, and answers where the model is kept, the `sha256` of its bytes and their size; `meta` answers the size of a stored model. Nothing is read from a file of the host, and the model's bytes are never sent back. |
| `manage_terminology` | `action`, `profile?`, `profile_id?`, `version?` | The vocabularies of the platform, each of which says what a subject's own words call a canonical term. `list` answers those the `User` may read; `save` stores one as theirs; `get` reads one. |
| `steer_satellite_beam` | `action`, `satellite_position_m?`, `satellite_velocity_mps?`, `target_position_m?`, `max_off_nadir_deg?`, `ground_position_m?`, `max_gain_db?`, `half_power_beamwidth_deg?`, `pointing_error_deg?`, `min_elevation_deg?`, `freq_ghz?`, `rain_rate_mm_h?`, `elevation_deg?`, `rain_height_km?`, `station_height_km?`, `polarization_tilt_deg?`, `carrier_freq_hz?`, `radial_velocity_mps?`, `velocity_estimate_error_mps?`, `edges?`, `src_id?`, `dst_id?`, `destinations?`, `objective?`, `min_capacity_mbps?` | What the engine's satellite modules compute. `steer_uv`: the (u, v) of a satellite's UV plane that a beam points at to reach a target on the ground. `tracking_gain`: the gain of a dish on the ground that follows a satellite. `rain_attenuation`: the attenuation of rain on a slant path. `doppler_precomp`: the carrier that pre-compensates a link's Doppler shift. `isl_route`: one route over inter-satellite links from `src_id` to `dst_id`, or the next hop towards each of `destinations` — never both, and never neither. |
| `ew_terrain_compute` | `action`, `sim_time_s?`, `band_low_hz?`, `band_high_hz?`, `sweep_bandwidth_hz?`, `sweep_period_s?`, `signal_detected_at_s?`, `reaction_delay_s?`, `dwell_s?`, `detected_center_hz?`, `jam_bandwidth_hz?`, `tracking_error_hz?`, `slot_index?`, `seed?`, `num_channels?`, `jammed_channels?`, `chip_rate_hz?`, `symbol_rate_hz?`, `rx_snr_db?`, `integration_time_s?`, `bandwidth_hz?`, `false_alarm_rate?`, `elevations_m?`, `origin_xy_m?`, `step_m?`, `nodata?`, `tx_pos_m?`, `rx_pos_m?`, `freq_hz?`, `num_samples?`, `k_factor?` | What the engine's electronic-warfare and terrain modules compute. `sweep_band`, `reactive_active` and `follower_band`: the band a sweep, a reactive or a follower jammer fills. `fhss_channel` and `fhss_collision`: where a frequency hopper calls, and the share of its channels a jammer holds. `dsss_gain`: the processing gain of a direct sequence. `lpi_detection`: a radiometer's chance of finding a signal. `terrain_los`: whether two antennas see each other over a table of ground heights, and what the ground costs them. |

### Data asset and realtime tools (4)

What an agent uses to register a `Collected Data Asset` from an export it holds, and to read and
feed the realtime streams through which a `Live Site` reports `Realtime Event`s. An export and
an event are arguments of the call, never a path. `manage_data_asset` changes nothing.

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `ingest_data_asset` | `adapter`, `asset_id`, `version`, `content?`, `content_base64?`, `filename?`, `binding_map`, `alignment_policy?` | A raw export registered as a `Collected Data Asset` of the signed-in `User`, as the console's upload and `wsim ingest` do, with the asset's summary. The export is sent as UTF-8 text in `content`, or as Base64 in `content_base64` — the way to send a Parquet export — and never both; `filename` says which format it is in. An asset is immutable: the same `asset_id` and `version` with another content is refused (`409`). |
| `manage_data_asset` | `action`, `asset_id?`, `version?` | The `Collected Data Asset`s the signed-in `User` may read — their own, and every asset for an `Administrator` — or how many bytes one asset's canonical Parquet file holds, and the name it is downloaded under. |
| `manage_realtime_stream` | `action`, `stream_id?`, `config?`, `events?`, `limit?` | The realtime streams of the signed-in `User`. `list`, `get` and `snapshot`: those they may read, one as it is configured, and one as it stands with its entities and its counts. `save`: configures one from `config`. `push_events`: takes a batch of at most 500 `Realtime Event`s, and says what the platform made of each, as live, stale, future or rejected; an event that is malformed is refused on its own, and the events around it are taken in. `events` and `rejections`: the newest events a stream took in or refused. |
| `manage_realtime_poller` | `action`, `config?`, `poller_id?` | For an `Administrator` alone; any other `User` is answered `403`. The pollers of the gateway, each of which makes it fetch the events of a stream from an address on a period. `list` answers them; `save` stores one from `config`, after checking its address; `delete` removes one, and the stream it fetched for stays configured. |

### Scenario composition tools (1)

| Tool | Arguments | What it answers |
| --- | --- | --- |
| `compose_scenario` | `spec`, `venue?`, `venue_id?`, `venue_version?`, `base_seed?`, `save?` | A scene composed from a declaration, node by node, as a `Twin Scene Bundle`: every node stands where the declaration places it, with the radio it describes, and the `Logical Link`s, traffic, jammers and control policies bound over them. The scene stands in the `Twin Venue` sent as `venue`, or named by `venue_id` with `venue_version`; where neither is given, it stands in a venue made round its nodes. Nothing is stored unless `save` is `true`, when the scene is saved to the scene library for the signed-in `User`. |

A composed scene is run like any other: call `submit_simulation` with its `scenario`, or open a
`Twin` session on it with `create_twin_session` and work in it.

### Prompts (4)

A prompt is a short text that walks an agent through one workflow: the tools to call in order,
the arguments that matter and the fields to read. Ask for one with `prompts/get`. The answer is a
list of messages for the model. An optional argument may be left out, an argument the prompt does
not declare is ignored, and a required argument left out or sent blank is refused with `-32602`.

| Prompt | Arguments | Walks through |
| --- | --- | --- |
| `discover-and-plan` | `goal` (optional) | `host_capabilities`, `list_primitives`, `list_venues`, `list_constellations`, `list_plugins`, `validate_scene`: discover, compose and validate before any `Job` is submitted. |
| `run-and-compare` | `baseline_run_id` (required), `variant_goal` (optional) | `edit_scene`, `submit_simulation`, `submit_experiment`, `wait_for_job`, `compare_runs`, `open_in_viewport`: make variants of a `Run`, and measure each against it. |
| `calibrate-venue` | `venue_id` (required), `asset_id` (optional) | `inspect_scene`, `compute_coverage`, `calibrate_field`, `recommend_stations`: calibrate the `Coverage Field` of a `Twin Venue`, and change nothing of its `Live Site`. |
| `diagnose-link-failure` | `run_id` (required), `node_id` (optional) | `playback_query` in its three tiers: find where and why a `Run` lost packets, and whether on the radio path, before it, or in the inputs of the run. |

## What every agent should expect

### Every call is made as one User

Every call is made as one signed-in `User`, and answers only for what that `User` may read. A
`Job`, a `Run`, a `Twin` session, a realtime stream, a scene or a `Twin Venue` that belongs to
another `User` is **not found**: the answer is `404` with the `error_code` `RESOURCE_NOT_FOUND`,
exactly as it is for an id that was never registered. It is never a `403`, and nothing in the
answer says whether the id exists or whose it is, whoever asks and whatever they already know
about it. An `Administrator` reads what belongs to every `User`: their jobs, runs, `Twin` sessions,
realtime streams, scenes and `Twin Venue`s, reached through tool calls such as `job_status`,
`playback_query` and `inspect_scene`. An `Mcp-Session-Id` is the one thing this does not extend
to: over Streamable HTTP it belongs strictly to the `User` who opened the session, and even an
`Administrator` is answered `404` with the `Mcp-Session-Id` of another `User` (see *The session.*
above).

An agent that receives a `404` should check the id against a listing made for the same `User`, such
as `list_venues` or `list_scenes`, and should then tell the `User`. It should not look for another
way to reach the object.

### A Live Site is only ever read

A `Twin Venue` states in its `site_boundary` what belongs to its `Live Site`: the real equipment
at the venue, which the platform reads and never commands. `has_live_site` says whether the venue
has one, and `locked_node_ids` and `locked_obstacle_ids` name its nodes and its obstacles. A call
that would change any of them is refused with `403` and the `error_code` `SITE_BOUNDARY_LOCKED`:

- `save_venue` or `save_scene` with a version that unlocks, moves, switches off or shrinks what
  belongs to the `Live Site`;
- `edit_scene` with an edit that would do the same;
- `create_twin_session` with a scene that leaves the `Live Site` other than its factory default
  has it, as one that lacks a locked station;
- `compose_scenario` with a declaration whose scene changes what belongs to the `Live Site`;
- `recommend_stations`, or `run_analysis` with `action: "recommend_stations"`, asked to consider
  switching off a locked station: `details.violations` names the stations at fault.

The refusal is a boundary and not a fault to get around. Change a planned object instead, or add
beside what is locked, and report the locked objects as they are.

### Jobs are asynchronous

`submit_simulation`, `submit_experiment`, `edit_scene` with `mode: "recompute"` and `manage_run`
with `action: "reproduce"` answer at once with a `Job`. Nothing has run at that moment.

- **Follow a `Job` with `wait_for_job`.** It answers when the `Job` has ended, or when `timeout_s`
  has passed, whichever comes first. `timeout_s` is greater than 0 and at most 60 seconds; the
  default is 10.
- **A timeout is not a failure.** When `timeout_s` has passed and the `Job` has not ended, the
  answer says so with `timed_out: true` and carries the `Job` as it stands. Make the same call
  again.
- **Read a `Job` once with `job_status`** when there is nothing to wait for.
- **Send an `idempotency_key` with a submission.** A request sent again under the same key is
  answered with the `Job` it first made, and never starts another.
- **Read what a `Job` made from `target_ref_id`,** once it has succeeded: the id of the `Run`, or
  of the `Experiment`. Read an `Experiment` with `experiment_detail`.

### Every answer fits a budget

A tool's result may take at most `65536` bytes as UTF-8 JSON: the default context budget, which
keeps one answer from filling a model's context window. A result that is larger is never dropped
and never sent whole. Part of it is sent, and the answer says so.

- **Lists are cut first.** The largest list in the result is cut to the longest prefix that fits.
  What is kept carries `truncated: true`, `omitted_items`, `total_bytes` and a `hint`.
- **A summary replaces what cannot be cut.** When no cut leaves the result small enough, the
  answer is `truncated: true`, `original_bytes`, the start of the text as `preview`, and a `hint`.
- **The `hint` says how to ask for less.** Follow it instead of asking again as before. The usual
  ways are:

| When the answer is too large | Ask again |
| --- | --- |
| `playback_query` in mode `frames` | With a smaller `limit`, of at most 20 windows a page, and page through the run with `from_idx` and `next_from_idx`. |
| `playback_query` in mode `detail` | For one node in one window, with `window_idx` and `node_id`. |
| `compute_coverage` | With a larger `step_m` or smaller `bounds_m`. |
| `list_primitives` | For one `category`, and without `include_schemas` unless the full schemas are needed. |

A prompt is under the same budget. When a caller's budget cannot hold all of its messages, the
first of them are sent whole and the answer is marked `truncated: true`.

### A failed call says why

A tool that refuses or fails still answers: `isError` is `true`, and `structuredContent` is an
envelope with `error_code`, `message`, `http_status`, `details` and `hint`. Read `hint` first: it
says what to do next. `details` names the argument or the object at fault.

| `error_code` | `http_status` | What it means, and what to do |
| --- | --- | --- |
| `SCHEMA_VALIDATION_ERROR` | 400 | An argument is missing, has the wrong shape or is outside its range. `details` names it. |
| `SEMANTIC_VALIDATION_ERROR` | 422 | The arguments are well formed but break a rule of the platform, as a scenario that does not compile. Read `message` and `details`. |
| `UNAUTHENTICATED` | 401 | No credentials the platform accepts came with the call. |
| `RESOURCE_NOT_FOUND` | 404 | Nothing of that kind is registered under the id for this `User`. |
| `FORBIDDEN` | 403 | The `User` may not do this. An `Administrator` is needed. |
| `SITE_BOUNDARY_LOCKED` | 403 | What the call would change belongs to a `Live Site`. |
| `IDEMPOTENCY_CONFLICT` | 409 | The `idempotency_key` already named another request. Send the first request again under it, or the new one under a new key. |
| `ENGINE_UNAVAILABLE` | 503 | The `Engine Backend` asked for cannot run on this host. Choose one named by `host_capabilities`. |
| `CONTROL_TIMEOUT` | 504 | The `Simulation Engine` did not answer a control command in time. Check that the host is not overloaded, and submit the `Job` again. |
| `INTERNAL_ERROR` | 500 | The platform failed, and the arguments are not at fault. Call once more; if it persists, report it to the `Administrator`. |

An answer with `valid: false` from `validate_scene` is **not** a failed call: the call succeeded,
and the answer reports the error that stopped the scenario from compiling.

A request that breaks the protocol is answered with a JSON-RPC error and no result: `-32601` for
an unknown method, `-32602` for parameters that are invalid (an unknown tool or prompt, a prompt
asked for without a required argument), and `-32603` for a failure inside the platform. No error
names a path of the host, a token, or anything that belongs to another `User`.

## Three workflows

Each workflow starts from its prompt, which says in full which arguments to send and which fields
to read. What follows is the shape of each.

### 1. Discover, plan and validate: `discover-and-plan`

Use it before the first `Job` is submitted, and whenever the host, the `Engine Backend` or the
venue changes.

```json
{"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": {"name": "discover-and-plan", "arguments": {"goal": "show whether the AGVs of a factory keep their links"}}}
```

1. Call `host_capabilities`. Keep an `engine_backend` that can run on this host; any other is
   refused later with `ENGINE_UNAVAILABLE`.
2. Call `list_primitives`, then again with `include_schemas: true` and a `category`, for the models
   the scenario will use.
3. Call `list_venues`, then `inspect_scene` with the `venue_id` and the `version` of one of them.
   For a scenario that runs through satellites, call `list_constellations` as well.
4. Call `list_plugins` for the `Python Plugin`s the scenario may bind.
5. Write the `ScenarioSpec` and call `validate_scene`. Correct what each error names, until the
   answer says `valid: true`.
6. Call `submit_simulation` with the scenario and an `idempotency_key`. Follow the `job_id` it
   answers with `wait_for_job`, until the `Job` has ended.
7. Read the `Run` with `playback_query`, and open it with `open_in_viewport`.

### 2. Run, wait, compare and open: `run-and-compare`

The `baseline_run_id` is the `target_ref_id` of the `Job` that made the baseline `Run`.

```json
{"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": {"name": "run-and-compare", "arguments": {"baseline_run_id": "run-0", "variant_goal": "what a second station does to throughput"}}}
```

1. Make one or more variant `Run`s. Call `submit_simulation` for each change that can be written
   as a whole `ScenarioSpec`, changing one thing at a time. Call `submit_experiment` for a sweep
   over parameters or seeds. Call `edit_scene`, with `mode: "recompute"`, for a small change to
   the scene of a `Twin` session the `User` has open in the Web Console.
2. Call `wait_for_job` for each `job_id`, until each `Job` has ended.
3. Call `compare_runs` with the ids of the variant `Run`s as `run_ids` and the baseline as
   `baseline_run_id`. Read how far each metric of each variant moved.
4. Call `open_in_viewport` with `kind: "run"` and the id of a `Run` as `target_id`, for the link
   that opens its playback in the Web Console.
5. If a variant lost packets, go on to the `diagnose-link-failure` prompt with its `run_id`: it
   reads the `Run` through `playback_query` in three tiers and tells a loss on the radio path from
   one that never reached it.

### 3. Calibrate a venue: `calibrate-venue`

```json
{"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": {"name": "calibrate-venue", "arguments": {"venue_id": "lab-studio", "asset_id": "walk-test-1"}}}
```

1. Call `list_venues` for the venue, and take a `version` from the answer.
2. Call `inspect_scene` with the `venue_id` and the `version`. Read `bounds_m` for the grid,
   `precomputed_fields` for the walks and the fields the venue ships, and `site_boundary` for what
   belongs to the `Live Site`.
3. Call `compute_coverage` with the `venue_id` and a `grid` of `bounds_m` and a coarse `step_m`.
   The answer names the field with `field_id`, and says how far it may be trusted.
4. Call `calibrate_field` with a `request` of `venue_id`, `field_id`, `asset_id` (the walk) and
   `asset_version` (the `version` of the venue). Compare `held_out_mae_db` with
   `uncalibrated_mae_db`: the `Calibration` is worth keeping only if the held-out error is the
   smaller.
5. Call `recommend_stations` with the `session_id` of a `Twin` session the `User` has open on the
   venue's scene. The answer says which `Base Station`s may be switched off, and never offers a
   station of the `Live Site`.

## A real scene, from a survey to a run

The three workflows above start from what the platform already holds. The real-scene tools start
from a place of the `User`'s own and take it to a `Run`. What follows is the shape of it;
`tools/list` gives every argument of each tool.

1. Call `import_venue` with the GeoJSON or the OSM XML of the place as `content`, and with a
   `venue_id` and a `name`. The answer is a `Twin Venue`.
2. Call `save_venue` with that document as `venue`. The answer carries the `sha256` of the venue,
   which the scene of the next step names it by.
3. Call `assemble_scene` with the `Twin Venue` as `venue`, and with a `bundle_id` and a `name`.
   The answer is a scene: a `Twin Scene Bundle` whose `scenario` is a `ScenarioSpec` with
   gateways, terminals and traffic, laid out after its `template`.
4. Run the scene, or work in it:
   - To run it, call `submit_simulation` with the `scenario` of the scene and an
     `idempotency_key`, follow the `Job` with `wait_for_job`, and read the `Run` with
     `playback_query`.
   - To work in it, call `save_scene` with the scene as `bundle`, then `create_twin_session` with
     it. The `session_id` is what `edit_scene` and `recommend_stations` are called with.
5. To sweep seeds or parameters over the scene, call `submit_experiment` with an `ExperimentSpec`
   whose `scenario` is the one of the scene. Once its `Job` has succeeded, call
   `experiment_detail` with its `target_ref_id` to read each variant with its metrics.
6. To read a walk test of the place, call `map_walk_csv` with its CSV as `content`. The answer is
   a measured walk with its `Binding Map` and its link rows, for the agent to read and compare.
   `calibrate_field` fits only a walk the `Twin Venue` ships: to calibrate on a walk of the
   `User`'s own, call `attach_measured_walk` with the CSV, the `venue_id` and `version` of the
   stored venue and a `new_version`. Then call `calibrate_field` with the walk's `field_id` as
   `asset_id`, the new version as `asset_version`, and a `Coverage Field` of the venue as
   `field_id`.

Every `Live Site` is kept along the way. A scene assembled in a venue that has one holds every
node the venue locks, as its first gateways.
