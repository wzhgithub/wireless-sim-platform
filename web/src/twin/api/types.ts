/**
 * The Digital Twin's requests and answers as the gateway carries them.
 *
 * Every shape here mirrors one frozen contract, field for field: the models of
 * `wsim/contracts/twin.py` and `wsim/contracts/realtime.py`, and the twin DTOs of
 * `wsim/contracts/gateway_api.py` (which add to a contract model only what the store
 * knows — who owns a record, the digest it is stored under, and when it was made).
 * The names are the contracts' own with `Json` appended, as the console's other wire
 * shapes are named. A Python tuple of a fixed length is a fixed-length array here; a
 * tuple of any length is an array.
 *
 * The types say what the gateway answers; nothing here checks an answer at run time.
 */

import type { RunManifestJson, SimulationMetricsSummaryJson } from "../../results/runData"

// -- enumerations, spelled as the gateway writes them -------------------------

/** A SHA-256 digest as the platform writes it: 64 lowercase hexadecimal characters. */
export type Sha256Hex = string

/** A share or a utilisation: from nothing (0) to all of it (1). */
export type Ratio = number

export type NodeRole = "terminal" | "relay" | "gateway" | "passive_monitor" | "jammer"
export type VenueKind = "campus_3d" | "indoor_lab" | "factory" | "high_speed_corridor"
export type ConfidenceLevel =
  | "measured_replay"
  | "hybrid_calibrated"
  | "model_assumption"
  | "extrapolated_or_fallback"
export type EngineBackendKind = "python_ref" | "ns3_5g_lena"
export type JobStatus = "pending" | "running" | "succeeded" | "failed" | "cancelled"

export type ObstacleShape = "box" | "polygon" | "cylinder"
export type SceneryKind = "road" | "river" | "green" | "tree" | "label"
export type PrecomputedFieldKind = "ray_field" | "measured_walk"
export type TimelineActionKind = "move" | "station_switch" | "interference" | "sample"
export type LinkDirection = "uplink" | "downlink"
export type PlaybackEventKind =
  | "handover"
  | "occlusion"
  | "interference"
  | "fault"
  | "control_decision"
export type CoverageMethod = "builtin_ray_caster" | "sionna_rt"
export type CoverageFieldSource =
  | "builtin_ray_caster"
  | "sionna_rt"
  | "measured"
  | "measured_calibrated"
export type CorrelationFactorKind =
  | "occlusion"
  | "handover"
  | "interference"
  | "congestion"
  | "fault"
  | "control_decision"
export type AlgorithmValueOrigin = "measured" | "modelled" | "archived"
export type AlgorithmStepStatus = "succeeded" | "failed" | "skipped"
export type LiveEditTarget = "node" | "radio_interface" | "obstacle" | "route" | "traffic_flow" | "jammer"
export type LiveEditOp = "set" | "add" | "remove"
export type JobStageName =
  | "gateway_ingest"
  | "compile_validate"
  | "materialize"
  | "engine_run"
  | "analyze_verify"
  | "archive"
export type JobStageStatus = "started" | "succeeded" | "failed"

export type RealtimeEventType =
  | "kinematics"
  | "rf_measurement"
  | "link_topology"
  | "fault_or_jammer"
  | "node_status"
export type RealtimeSourceKind = "live_field" | "replay"
export type RealtimeEventStatus = "live" | "stale" | "future" | "rejected"

/** A point or a size in metres on the venue's three axes. */
export type Vec3 = readonly [number, number, number]

// -- the venue: what stands in a place -----------------------------------------

/** Where an imported model stands in a venue (`VenueTransform`). */
export interface VenueTransformJson {
  readonly position_m: Vec3
  readonly rotation_deg: Vec3
  readonly scale: number
}

/**
 * A body a radio wave may have to pass through (`VenueObstacle`). A `box` or a
 * `cylinder` is centred on `position_m`; a `polygon` is the area inside
 * `footprint_m`, rising from `position_m[2]` by `size_m[2]`.
 */
export interface VenueObstacleJson {
  readonly obstacle_id: string
  readonly name: string
  readonly shape: ObstacleShape
  readonly position_m: Vec3
  readonly size_m: Vec3
  readonly rotation_deg: Vec3
  readonly footprint_m: ReadonlyArray<readonly [number, number]> | null
  readonly material: string
  readonly attenuation_db: number
  readonly editable: boolean
  /** True exactly when the venue's site boundary lists the obstacle: it belongs to a Live Site. */
  readonly site_locked: boolean
}

/** Something drawn in a venue that a radio wave ignores (`VenueSceneryItem`). */
export interface VenueSceneryItemJson {
  readonly scenery_id: string
  readonly kind: SceneryKind
  readonly name: string
  readonly position_m: Vec3
  readonly size_m: Vec3
  readonly rotation_deg: Vec3
  readonly points_m: ReadonlyArray<readonly [number, number]>
  readonly attributes: Readonly<Record<string, string>>
}

/** An imported glTF or GLB model that gives a venue part of its appearance (`GltfAssetRef`). */
export interface GltfAssetRefJson {
  readonly asset_sha256: Sha256Hex
  readonly uri: string
  readonly transform: VenueTransformJson
}

/** A named path in a venue that a node can be told to follow (`VenueRoute`). */
export interface VenueRouteJson {
  readonly route_id: string
  readonly name: string
  /** The waypoints in absolute venue coordinates, in metres. */
  readonly waypoints_m: ReadonlyArray<Vec3>
  readonly closed_loop: boolean
  readonly default_speed_mps: number
}

/** What of a venue belongs to a Live Site, which is looked at and never changed (`SiteBoundaryConfig`). */
export interface SiteBoundaryConfigJson {
  readonly has_live_site: boolean
  readonly locked_node_ids: readonly string[]
  readonly locked_obstacle_ids: readonly string[]
  readonly boundary_statement: string
  readonly factory_default_snapshot_sha256: Sha256Hex | null
}

/** A field computed before a run and stored with a venue (`PrecomputedFieldRef`). */
export interface PrecomputedFieldRefJson {
  readonly field_id: string
  readonly name: string
  readonly kind: PrecomputedFieldKind
  /** Who computed a ray field, such as `sionna_rt`; for a walk, what made it when a program did (`synthetic_reference`), and empty when a campaign recorded it. */
  readonly method: string
  readonly center_freq_hz: number | null
  readonly uri: string
  readonly artifact_sha256: Sha256Hex
  readonly source_note: string
}

/** The frame a venue's metres are read in, and the picture drawn under it in the 2D view. */
export interface VenueCoordinateSystemJson {
  readonly basemap_uri: string | null
  readonly basemap_sha256: Sha256Hex | null
  readonly origin_note: string
}

/** The venue's bounds in metres: `[min_x, max_x, min_y, max_y, min_z, max_z]`. */
export type VenueBounds = readonly [number, number, number, number, number, number]

/** A place to simulate, as a document of its own (`TwinVenue`). */
export interface TwinVenueJson {
  readonly venue_id: string
  readonly version: string
  readonly name: string
  readonly kind: VenueKind
  readonly seed: number
  readonly description: string
  readonly bounds_m: VenueBounds
  readonly coordinate_system: VenueCoordinateSystemJson
  readonly obstacles: readonly VenueObstacleJson[]
  readonly scenery: readonly VenueSceneryItemJson[]
  readonly gltf_assets: readonly GltfAssetRefJson[]
  readonly routes: readonly VenueRouteJson[]
  readonly site_boundary: SiteBoundaryConfigJson
  readonly precomputed_fields: readonly PrecomputedFieldRefJson[]
}

/** One version of a venue, by the digest of its content (`TwinVenueRef`). */
export interface TwinVenueRefJson {
  readonly venue_id: string
  readonly version: string
  readonly sha256: Sha256Hex
}

// -- the scene, its script and its snapshots ------------------------------------

/** One timed intervention in a scene (`TimelineAction`). */
export interface TimelineActionJson {
  readonly action_id: string
  readonly kind: TimelineActionKind
  readonly at_s: number
  readonly target_id: string
  readonly params: Readonly<Record<string, unknown>>
}

/** What maps a collector's names onto the scenario's nodes (`BindingMap`). */
export interface BindingMapJson {
  readonly raw_to_node_id: Readonly<Record<string, string>>
  readonly raw_to_interface_id: Readonly<Record<string, string>>
  readonly raw_time_origin_iso: string
}

/**
 * A twin configuration: one version of a venue, the scenario run in it, a script of
 * timed actions and the Binding Map (`TwinSceneBundle`). The scenario itself is the
 * console's scenario document; the twin reads only its identity from it.
 */
export interface TwinSceneBundleJson {
  readonly bundle_id: string
  readonly name: string
  readonly description: string
  readonly venue: TwinVenueRefJson
  readonly scenario: Readonly<Record<string, unknown>> & {
    readonly scenario_id: string
    readonly base_seed: number
    readonly duration_s: number
  }
  readonly timeline_actions: readonly TimelineActionJson[]
  readonly binding_map: BindingMapJson
}

/** The state of a twin session saved at one virtual time (`TwinSnapshot`). */
export interface TwinSnapshotJson {
  readonly snapshot_id: string
  readonly name: string
  readonly session_id: string
  readonly run_id: string | null
  readonly sim_time_s: number
  readonly state: Readonly<Record<string, unknown>>
}

// -- playback: a run window by window -------------------------------------------

/** One span of Physical Resource Blocks given to one node in one slot (`PrbAllocationEntry`). */
export interface PrbAllocationEntryJson {
  readonly slot_index: number
  readonly node_id: string
  readonly link_direction: LinkDirection
  readonly start_prb: number
  readonly prb_count: number
}

/** One terminal over one window of a run, as the playback draws it (`TerminalWindowSample`). */
export interface TerminalWindowSampleJson {
  readonly node_id: string
  readonly position_m: Vec3
  /** The node's Serving Base Station; null while it is served by none. */
  readonly serving_node_id: string | null
  readonly rsrp_dbm: number | null
  readonly sinr_db: number | null
  readonly effective_throughput_mbps: number
  readonly queue_depth: number
  readonly lost_packets: number
  readonly retransmissions: number
  readonly mean_latency_ms: number | null
  readonly occluded: boolean
  readonly occluding_obstacle_ids: readonly string[]
  readonly prb_used: number
  readonly handover_count: number
}

/** One base station over one window of a run (`StationWindowSample`). */
export interface StationWindowSampleJson {
  readonly node_id: string
  readonly online: boolean
  readonly attached_terminals: number
  readonly downlink_throughput_mbps: number
  readonly uplink_throughput_mbps: number
  readonly prb_utilization: Ratio
  readonly load: Ratio
}

/** One Cell Handover: a terminal's Serving Base Station changing (`HandoverEventRecord`). */
export interface HandoverEventRecordJson {
  readonly sim_time_s: number
  readonly node_id: string
  /** Null when the terminal was served by no station before. */
  readonly previous_station_id: string | null
  readonly target_station_id: string
  readonly reason: string
}

/** A moment of a run that the timeline marks, to jump to (`PlaybackEventMarker`). */
export interface PlaybackEventMarkerJson {
  readonly sim_time_s: number
  readonly kind: PlaybackEventKind
  readonly node_id: string | null
  readonly label: string
}

/** A node as the playback lists it before the first frame (`PlaybackNodeInfo`). */
export interface PlaybackNodeInfoJson {
  readonly node_id: string
  readonly role: NodeRole
  /** The terminal's type in its own words, as `pedestrian` or `agv`; empty for a station. */
  readonly terminal_type: string
  readonly position_m: Vec3
  readonly serving_node_id: string | null
}

/** One statistics window of a run (`PlaybackFrame`). */
export interface PlaybackFrameJson {
  readonly window_index: number
  readonly start_s: number
  /** The virtual time the window ends at, which it does not include. */
  readonly stop_s: number
  readonly network: SimulationMetricsSummaryJson
  readonly stations: readonly StationWindowSampleJson[]
  readonly terminals: readonly TerminalWindowSampleJson[]
  readonly handovers: readonly HandoverEventRecordJson[]
}

/** What the playback needs before its first frame: the shape of the run and its static cast. */
export interface PlaybackMetaJson {
  readonly run_id: string
  readonly scenario_id: string
  readonly duration_s: number
  readonly window_ms: number
  readonly frame_count: number
  readonly engine_backend: EngineBackendKind
  readonly confidence_level: ConfidenceLevel
  readonly nodes: readonly PlaybackNodeInfoJson[]
  readonly events: readonly PlaybackEventMarkerJson[]
}

/** One page of a run's frames (`PlaybackFramesPage`). */
export interface PlaybackFramesPageJson {
  readonly run_id: string
  readonly from_idx: number
  readonly limit: number
  readonly total_frames: number
  readonly frames: readonly PlaybackFrameJson[]
  /** Where the page after this one starts; null when this is the last. */
  readonly next_from_idx: number | null
}

/** One hop of one packet, as a window's detail lists its packets (`PacketEventRecord` of `wsim.contracts.models`). */
export interface PacketEventRecordJson {
  readonly sim_time_s: number
  readonly lineage: {
    readonly flow_id: string
    readonly flow_packet_id: string
    readonly hop_id: number
    readonly transmission_id: string
    readonly attempt_id: number
  }
  readonly src_node_id: string
  readonly src_interface_id: string
  readonly dst_node_id: string
  readonly dst_interface_id: string
  readonly delivered_hop: boolean
  readonly rx_power_dbm: number | null
  readonly interference_dbm: number | null
  readonly noise_dbm: number | null
  readonly effective_sinr_db: number | null
  readonly per: number | null
  readonly failure_reason: string | null
  readonly rng_stream_id: string
}

/**
 * The detail of one node in one window: its Physical Resource Blocks slot by slot
 * and its packets one by one, read only when asked for (`PlaybackDetailResponse`).
 * A run on the containerized engine may carry no PRB trace, so both lists may be empty.
 */
export interface PlaybackDetailResponseJson {
  readonly run_id: string
  readonly window_idx: number
  readonly node_id: string
  readonly prb_allocations: readonly PrbAllocationEntryJson[]
  readonly packets: readonly PacketEventRecordJson[]
}

// -- coverage fields, their calibration and the analyses of a scene ------------

/** A rectangular grid of points at one height over a venue (`CoverageGridSpec`). */
export interface CoverageGridSpecJson {
  /** `[min_x, max_x, min_y, max_y]`, in metres. */
  readonly bounds_m: readonly [number, number, number, number]
  readonly step_m: number
  readonly height_m: number
  readonly method: CoverageMethod
}

/** A Coverage Field over a grid: a row for every step in y, a value in it for every step in x. */
export interface CoverageFieldResponseJson {
  readonly field_id: string
  readonly venue_id: string
  readonly venue_version: string
  readonly run_id: string | null
  readonly grid: CoverageGridSpecJson
  readonly source: CoverageFieldSource
  readonly metric: string
  readonly unit: string
  readonly values: ReadonlyArray<readonly number[]>
  readonly confidence_level: ConfidenceLevel
  readonly artifact_sha256: Sha256Hex | null
}

/** A coverage field against the baseline it was set from, in dB at every point. */
export interface CoverageDeltaResponseJson {
  readonly baseline_field_id: string
  readonly field_id: string
  readonly grid: CoverageGridSpecJson
  readonly delta_db: ReadonlyArray<readonly number[]>
  readonly mean_delta_db: number
  readonly min_delta_db: number
  readonly max_delta_db: number
  readonly confidence_level: ConfidenceLevel
}

/** A request to fit how far a coverage field is from a measured walk. */
export interface BiasRegressionRequestJson {
  readonly venue_id: string
  readonly field_id: string
  readonly asset_id: string
  readonly asset_version: string
  readonly binding_map: BindingMapJson
}

/** What stands behind one quantity, in the terms of the glossary's Data Origin (`DataOrigin`). */
export interface DataOriginJson {
  /** Which of the five stands behind it: a configuration, a derivation from geometry, a Simulation Engine statistic, a derivation from a Collected Data Asset, or a network identity or event. */
  readonly kind: "configuration" | "geometry" | "engine_statistic" | "collected_data" | "network_event"
  /** Who computed it: a tracer, the engine, a measurement or an estimate; empty where nothing computed it. */
  readonly computed_by: string
  /** Who was asked to compute it, when that is not who did: Sionna RT on a host without it. */
  readonly asked_of: string | null
  /** Whether it is an estimate; an estimate is never shown in the place of an exact value. */
  readonly is_estimate: boolean
  /** What the value leaves out, or how who computed it is to be read. */
  readonly note: string
}

/** Whether the readings of a walk are a measurement, or stand in for one as synthetic reference data. */
export type MeasurementKind = "recorded" | "synthetic_reference"

/** A fitted line from a coverage field to a walk, and its errors (`BiasRegressionResponse`). */
export interface BiasRegressionResponseJson {
  readonly field_id: string
  readonly sample_count: number
  readonly intercept_db: number
  readonly slope: number
  /** Null when there are too few distinct points for the fit to have one. */
  readonly r_squared: number | null
  /** The error of the fitted line on the readings it was fitted on. */
  readonly mae_db: number
  readonly rmse_db: number
  readonly corrected_field_id: string | null
  readonly confidence_level: ConfidenceLevel
  /** How many readings were held out of the fit; absent for an answer written before any was. */
  readonly held_out_count?: number
  /** How the held-out readings were chosen: whole walks, or the last part of the one walk. */
  readonly held_out_by?: "walk" | "group" | null
  /** The error before any calibration, on the readings held out. */
  readonly uncalibrated_mae_db?: number | null
  readonly uncalibrated_rmse_db?: number | null
  /** The Hold-out Error: the fitted line's error on the readings held out of the fit. */
  readonly held_out_mae_db?: number | null
  readonly held_out_rmse_db?: number | null
  /** Whether the readings were recorded by a campaign or made as synthetic reference data. */
  readonly measurement_kind?: MeasurementKind | null
}

/** A request for the Calibration of a coverage field against every walk its venue ships (`CoverageCalibrationRequest`). */
export interface CoverageCalibrationRequestJson {
  readonly venue_id: string
  readonly venue_version: string
  readonly field_id: string
}

/** The Calibration of a coverage field against its venue's walks (`CoverageCalibration`). */
export interface CoverageCalibrationJson {
  readonly venue_id: string
  readonly venue_version: string
  readonly field_id: string
  /** Whether the field was calibrated against what the venue ships. */
  readonly calibrated: boolean
  /** Why there is none, when there is none. */
  readonly reason: "no_measurement" | "no_measured_point_on_the_field" | null
  /** How many walks the venue ships. */
  readonly walk_count: number
  /** `recorded` only when every walk was; `synthetic_reference` otherwise; null when the venue ships no walk. */
  readonly measurement_kind: MeasurementKind | null
  /** What stands behind the field that was calibrated. */
  readonly field_origin: DataOriginJson
  /** What stands behind the readings: a Collected Data Asset, or the venue's geometry when a program made them. */
  readonly measurement_origin: DataOriginJson | null
  /** The fit, with the error before it, its error on the readings it was fitted on and its Hold-out Error. */
  readonly fit: BiasRegressionResponseJson | null
}

/** A request for the best set of base stations to leave on in a scene. */
export interface StationRecommendationRequestJson {
  readonly session_id: string
  readonly candidate_station_ids: readonly string[]
  readonly min_rsrp_dbm: number
  readonly target_coverage_ratio: Ratio
  readonly min_effective_throughput_mbps: number
  readonly max_combinations: number
}

/** One set of base stations left on, and how the scene does with it. */
export interface StationCombinationCandidateJson {
  readonly station_ids: readonly string[]
  readonly coverage_ratio: Ratio
  readonly mean_effective_throughput_mbps: number
  readonly mean_rsrp_dbm: number | null
  readonly score: number
  readonly feasible: boolean
  /** True while the numbers are an estimate rather than those of a run. */
  readonly is_estimate: boolean
}

/** The sets of base stations considered, best first, and the one recommended. */
export interface StationRecommendationResponseJson {
  readonly candidates: readonly StationCombinationCandidateJson[]
  readonly recommended: StationCombinationCandidateJson | null
  readonly combinations_evaluated: number
  readonly is_estimate: boolean
}

/** One possible cause of a change in a metric, and how much it lines up with it. */
export interface CorrelationFactorJson {
  readonly kind: CorrelationFactorKind
  /** From -1 to 1. */
  readonly correlation: number
  readonly contribution: Ratio
  readonly node_id: string | null
  readonly explanation: string
}

/** Why a metric moved between two runs. */
export interface CorrelationAnalysisResponseJson {
  readonly run_id: string
  readonly baseline_run_id: string | null
  readonly node_id: string | null
  readonly window_idx: number | null
  readonly metric: string
  readonly factors: readonly CorrelationFactorJson[]
  readonly primary_factor: CorrelationFactorKind | null
  readonly summary: string
}

// -- algorithms benchmarked against one another ---------------------------------

/** One number of an algorithm's result, and where it comes from. */
export interface AlgorithmMetricJson {
  readonly value: number
  readonly origin: AlgorithmValueOrigin
  readonly unit: string
}

/** One line of a benchmark chart. */
export interface AlgorithmCurveJson {
  readonly values: readonly number[]
  readonly origin: AlgorithmValueOrigin
  readonly unit: string
  readonly label: string
}

/** One step of an algorithm's pipeline: what it was given, what it produced and how long it took. */
export interface AlgorithmPipelineStepJson {
  readonly step_id: string
  readonly index: number
  readonly label: string
  readonly status: AlgorithmStepStatus
  readonly input_sha256: Sha256Hex | null
  readonly output_sha256: Sha256Hex | null
  readonly elapsed_ms: number
}

/** What an algorithm is run on. */
export interface AlgorithmBenchmarkInputJson {
  readonly run_id: string | null
  readonly venue_id: string | null
  readonly dataset_uri: string | null
  readonly dataset_sha256: Sha256Hex | null
  readonly seed: number
}

/** What one algorithm made of one input. */
export interface AlgorithmBenchmarkResultJson {
  readonly algorithm_id: string
  readonly algorithm_version: string
  /** Where the algorithm's implementation comes from. */
  readonly provenance: string
  readonly metrics: Readonly<Record<string, AlgorithmMetricJson>>
  readonly curves: Readonly<Record<string, AlgorithmCurveJson>>
  readonly pipeline: readonly AlgorithmPipelineStepJson[]
  readonly params: Readonly<Record<string, unknown>>
  readonly input: AlgorithmBenchmarkInputJson
  readonly elapsed_ms: number
  readonly confidence_level: ConfidenceLevel
}

/** An algorithm as the comparison page lists it. */
export interface AlgorithmSummaryJson {
  readonly plugin_id: string
  readonly plugin_version: string
  readonly algorithm_id: string
  readonly name: string
  readonly provenance: string
  readonly param_schema: Readonly<Record<string, unknown>>
  readonly metric_names: readonly string[]
}

// -- the words the console uses ---------------------------------------------------

/** A named vocabulary: for each canonical term, what a subject's own words call it (`TerminologyProfile`). */
export interface TerminologyProfileJson {
  readonly profile_id: string
  readonly version: string
  readonly name: string
  readonly description: string
  /**
   * Each canonical term under the key `termKey` gives it (NFKC, no format characters,
   * stripped, lower case), and its labels in NFKC without format characters.
   */
  readonly aliases: Readonly<Record<string, readonly string[]>>
}

// -- a live edit and its recomputation --------------------------------------------

/** One change made to a scene as it runs (`LiveEditPatch`). */
export interface LiveEditPatchJson {
  readonly target_kind: LiveEditTarget
  readonly target_id: string
  /** The field set; empty when a thing is added or removed. */
  readonly field: string
  readonly op: LiveEditOp
  readonly value: unknown
}

/**
 * One edit of a running twin session, and the exact recomputation it asks for
 * (`TwinLiveEditRequest`). `edit_seq` counts a session's edits from one, each greater
 * than the last: an edit that arrives after a later one has been superseded.
 */
export interface TwinLiveEditRequestJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly base_run_id: string
  readonly edit_time_s: number
  readonly delta_patch: readonly LiveEditPatchJson[]
  readonly engine_backend: EngineBackendKind
}

/** What is answered at once to an edit: the estimate of its effect, and the recomputation queued. */
export interface TwinLiveEditEstimateResponseJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly job_id: string
  /** The recomputations of earlier edits that this edit made unnecessary, and that were cancelled. */
  readonly superseded_job_ids: readonly string[]
  /** The virtual time of the checkpoint the recomputation resumes from; null when it starts over. */
  readonly resumed_from_s: number | null
  readonly estimate: Readonly<Record<string, unknown>>
}

/** How the exact recomputation of one edit stands, or stood (`TwinRecomputeResponse`). */
export interface TwinRecomputeResponseJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly job_id: string
  readonly status: JobStatus
  /** The run holding the exact results, once there is one. */
  readonly run_id: string | null
  readonly base_run_id: string | null
  readonly resumed_from_s: number | null
  readonly error_code: string | null
  readonly error_message: string
}

// -- the job pipeline and the engine backends ---------------------------------------

/** One call record of the job pipeline: one stage of one job (`JobStageEvent`). The summaries are redacted. */
export interface JobStageEventJson {
  readonly event_id: number
  readonly job_id: string
  readonly run_id: string | null
  readonly trace_id: string
  readonly stage: JobStageName
  readonly status: JobStageStatus
  readonly api_path: string
  /** When the stage began, as UTC ISO-8601 text. */
  readonly started_at: string
  readonly finished_at: string | null
  readonly elapsed_ms: number | null
  readonly request_summary: Readonly<Record<string, unknown>>
  readonly response_summary: Readonly<Record<string, unknown>>
}

/** What an Administrator changes about the job scheduler; a field left out is left as it is. */
export interface SchedulerControlPatchJson {
  readonly max_job_workers: number | null
  readonly paused: boolean | null
}

/** The job scheduler as it stands (`SchedulerControlStatus`). */
export interface SchedulerControlStatusJson {
  readonly max_job_workers: number
  readonly paused: boolean
  readonly jobs_pending: number
  readonly jobs_running: number
  readonly gpu_worker_slots: number
  /** Inference slots holding a batch right now; null when the gateway cannot tell. */
  readonly gpu_slots_in_use: number | null
}

/** Whether one engine backend can be run on this host, and why it cannot when it cannot (`EngineBackendStatus`). */
export interface EngineBackendStatusJson {
  readonly backend: EngineBackendKind
  readonly available: boolean
  /** Why the backend cannot be run, as `docker_image_not_found`; null when it can. */
  readonly reason: string | null
  readonly image_digest: string | null
  readonly engine_capability_api: string | null
}

// -- the Real-Time Event IDL v1 ------------------------------------------------------

/** The version of the IDL a batch declares, and the only one the platform reads. */
export type RealtimeIdlVersion = "1.0"

/** One event from a live site or a replay (`RealtimeEvent`). */
export interface RealtimeEventJson {
  readonly event_id: string
  /** The collector's count of the event in its stream, which grows from one event to the next. */
  readonly seq: number
  /** When the event happened, as UTC ISO-8601 text, exactly as the collector wrote it. */
  readonly timestamp_utc: string
  /** The collector's own name for the thing, which the Binding Map translates to a canonical node. */
  readonly object_id: string
  /** The Radio Interface when the node has more than one; left out for the node as a whole. */
  readonly interface_id: string | null
  readonly event_type: RealtimeEventType
  /** What the event carries, by its type: the fields the IDL defines for it. */
  readonly payload: Readonly<Record<string, unknown>>
}

/**
 * A Realtime Event as the platform took it in: bound to a node of the scenario, marked with what
 * it made of it, and stamped with two times. A subscription to a stream sends these, one message
 * each (`RealtimeEventRecord` of the realtime service).
 */
export interface RealtimeEventRecordJson {
  readonly stream_id: string
  /** Where the event stood among those the platform took in, counted from zero. */
  readonly index: number
  /** The event as its collector wrote it. */
  readonly event: RealtimeEventJson
  /** The canonical node the event was bound to. */
  readonly node_id: string
  readonly interface_id: string | null
  readonly status: RealtimeEventStatus
  readonly source_kind: RealtimeSourceKind
  /** When the event happened, as its collector wrote it. */
  readonly event_time_utc: string
  /** When the platform took the event in, as UTC ISO-8601 text. */
  readonly ingested_at_utc: string
  /** The run's own time the event was bound to; null when it is bound to none. */
  readonly sim_time_s: number | null
  /** A newer report of the same entity had already arrived: the event was counted, and did not move the entity. */
  readonly out_of_order: boolean
}

/** The envelope every push and every poll answers with; a batch holds at most 5,000 events. */
export interface RealtimeEventBatchJson {
  readonly schema_version: RealtimeIdlVersion
  readonly stream_id: string
  readonly source_kind: RealtimeSourceKind
  readonly events: readonly RealtimeEventJson[]
}

/** An event the platform refused, and why. */
export interface RejectedRealtimeEventJson {
  /** Where the event stood in its batch, counted from zero. */
  readonly index: number
  readonly event_id: string
  readonly object_id: string
  readonly reason: string
  readonly message: string
}

/** What the platform made of one batch: the four statuses account for every event received. */
export interface RealtimeIngestResultJson {
  readonly stream_id: string
  readonly received: number
  readonly live: number
  readonly stale: number
  readonly future: number
  readonly rejected: number
  readonly rejections: readonly RejectedRealtimeEventJson[]
}

/** A realtime stream: where its events come from, how they are bound, and after how long one is stale. */
export interface RealtimeStreamConfigJson {
  readonly stream_id: string
  readonly name: string
  readonly source_kind: RealtimeSourceKind
  readonly binding_map: BindingMapJson
  readonly stale_after_ms: number
  readonly future_tolerance_ms: number
  readonly enabled: boolean
}

/** A poller: the gateway fetching a stream's events from an http or https address on a period. */
export interface RealtimePollerConfigJson {
  readonly poller_id: string
  readonly stream_id: string
  readonly url: string
  readonly poll_interval_ms: number
  readonly timeout_ms: number
  /** Their values are secrets, which no answer to the console repeats. */
  readonly headers: Readonly<Record<string, string>>
  readonly enabled: boolean
}

/** A canonical node as a stream last reported it, and whether what it reported still counts. */
export interface RealtimeEntityStateJson {
  readonly node_id: string
  readonly stream_id: string
  readonly interface_id: string | null
  readonly status: RealtimeEventStatus
  readonly last_seq: number | null
  /** When the last event happened, as its collector wrote it. */
  readonly last_event_timestamp_utc: string | null
  /** When the platform took the last event in, as UTC ISO-8601 text. */
  readonly last_ingested_at_utc: string | null
  readonly position_m: Vec3 | null
  readonly velocity_mps: Vec3 | null
  /** The latest payload of each event type the node has reported, by event type. */
  readonly payloads: Readonly<Record<string, unknown>>
}

/** A stream as it stands: its entities, how many events it has taken in, and when the last one came. */
export interface RealtimeStreamSnapshotJson {
  readonly stream_id: string
  readonly source_kind: RealtimeSourceKind
  readonly enabled: boolean
  readonly received: number
  readonly live: number
  readonly stale: number
  readonly future: number
  readonly rejected: number
  readonly last_event_timestamp_utc: string | null
  readonly last_ingested_at_utc: string | null
  readonly entities: readonly RealtimeEntityStateJson[]
}

// -- what a twin request carries, and what an answer repeats ---------------------------

/** A refusal as the gateway answers it (`ErrorEnvelope`). */
export interface ErrorEnvelopeJson {
  readonly error_code: string
  readonly message: string
  readonly details: Readonly<Record<string, unknown>>
}

/** The run manifest of a twin run: the console's manifest with the fields the Digital Twin adds to it. */
export interface TwinRunManifestJson extends RunManifestJson {
  readonly engine_image_digest: string
  readonly engine_capability_api: string
  readonly scenario_canonical_digest: Sha256Hex
  readonly build_plan_digest: Sha256Hex
  readonly engine_backend: EngineBackendKind
  /** The Twin Venue the scenario ran in, as `venue_id@version`; null for a run without one. */
  readonly venue_ref: string | null
  /** The length of the statistics windows the run was aggregated into, in milliseconds. */
  readonly window_ms: number
}

/** A venue to store, and the same venue as the gateway answers it with what the store knows. */
export interface TwinVenueUpsertRequestJson {
  readonly venue: TwinVenueJson
}

export interface TwinVenueResponseJson {
  readonly venue: TwinVenueJson
  /** The canonical digest of the venue, under which its version is stored. */
  readonly sha256: Sha256Hex
  /** The user the venue belongs to; null for one the platform ships. */
  readonly owner_user_id: string | null
  readonly created_at: string
}

/** One venue of the venue page's listing. */
export interface TwinVenueSummaryJson {
  readonly venue_id: string
  readonly version: string
  readonly name: string
  readonly kind: VenueKind
  readonly sha256: Sha256Hex
  readonly owner_user_id: string | null
  readonly created_at: string
}

export interface TwinVenueListResponseJson {
  readonly venues: readonly TwinVenueSummaryJson[]
}

/** A scene to save to the scene library under a name, and the same scene as the gateway answers it. */
export interface TwinSceneBundleSaveRequestJson {
  readonly bundle: TwinSceneBundleJson
}

export interface TwinSceneBundleResponseJson {
  readonly bundle: TwinSceneBundleJson
  readonly sha256: Sha256Hex
  readonly owner_user_id: string | null
  readonly created_at: string
}

/** One saved scene of the scene library's listing. */
export interface TwinSceneBundleSummaryJson {
  readonly bundle_id: string
  readonly name: string
  readonly venue_id: string
  readonly venue_version: string
  readonly sha256: Sha256Hex
  readonly owner_user_id: string | null
  readonly created_at: string
}

export interface TwinSceneBundleListResponseJson {
  readonly bundles: readonly TwinSceneBundleSummaryJson[]
}

/** A twin session to open on a scene. */
export interface TwinSessionCreateRequestJson {
  readonly bundle: TwinSceneBundleJson
  readonly engine_backend: EngineBackendKind
  readonly window_ms: number
}

/** A twin session as the workbench reads it back. */
export interface TwinSessionResponseJson {
  readonly session_id: string
  readonly owner_user_id: string | null
  readonly engine_backend: EngineBackendKind
  readonly window_ms: number
  readonly venue: TwinVenueRefJson
  /** The number of the newest edit the session has accepted; null before the first. */
  readonly latest_edit_seq: number | null
  readonly base_run_id: string | null
  readonly created_at: string
  readonly updated_at: string
}

/** A snapshot to save. */
export interface TwinSnapshotCreateRequestJson {
  readonly session_id: string
  readonly name: string
  readonly run_id: string | null
  readonly sim_time_s: number
  readonly state: Readonly<Record<string, unknown>>
}

export interface TwinSnapshotResponseJson {
  readonly snapshot: TwinSnapshotJson
  readonly created_at: string
}

export interface TwinSnapshotListResponseJson {
  readonly snapshots: readonly TwinSnapshotResponseJson[]
}

/** The grid a coverage field is asked over: as `CoverageGridSpecJson`, with the tracer named only where a person chose one. */
export type CoverageGridRequestJson = Omit<CoverageGridSpecJson, "method"> & { readonly method?: CoverageMethod }

/** A request to compute a coverage field over a venue's grid; a grid that names no tracer is traced by the host's default. */
export interface CoverageRecomputeRequestJson {
  readonly venue_id: string
  readonly grid: CoverageGridRequestJson
}

/** A request to run one benchmark algorithm on an input, with values for its parameters. */
export interface AlgorithmBenchmarkRunRequestJson {
  readonly algorithm_id: string
  readonly input: AlgorithmBenchmarkInputJson
  readonly params: Readonly<Record<string, unknown>>
}

export interface AlgorithmBenchmarkRunResponseJson {
  readonly result: AlgorithmBenchmarkResultJson
}

/** Every algorithm registered with the platform, as the comparison page offers them. */
export interface AlgorithmListResponseJson {
  readonly algorithms: readonly AlgorithmSummaryJson[]
}

/** Several algorithms' results of one input, to read side by side. */
export interface AlgorithmCompareResponseJson {
  readonly results: readonly AlgorithmBenchmarkResultJson[]
}

/** A realtime stream to configure, and the same stream as the gateway answers it. */
export interface RealtimeStreamUpsertRequestJson {
  readonly config: RealtimeStreamConfigJson
}

export interface RealtimeStreamResponseJson {
  readonly config: RealtimeStreamConfigJson
  readonly created_at: string
  readonly updated_at: string
}

export interface RealtimeStreamListResponseJson {
  readonly streams: readonly RealtimeStreamResponseJson[]
}

/** A poller for an Administrator to create. */
export interface RealtimePollerCreateRequestJson {
  readonly config: RealtimePollerConfigJson
}

/** One poller as the API answers it: never the value of a header, only the headers' names. */
export interface RealtimePollerResponseJson {
  readonly poller_id: string
  readonly stream_id: string
  readonly url: string
  readonly poll_interval_ms: number
  readonly timeout_ms: number
  readonly header_names: readonly string[]
  readonly enabled: boolean
  readonly created_at: string
  readonly updated_at: string
}

export interface RealtimePollerListResponseJson {
  readonly pollers: readonly RealtimePollerResponseJson[]
}

/** A terminology profile to store: one the platform ships a new version of, or one imported. */
export interface TerminologyProfileUpsertRequestJson {
  readonly profile: TerminologyProfileJson
}

export interface TerminologyProfileResponseJson {
  readonly profile: TerminologyProfileJson
  readonly sha256: Sha256Hex
  /** The user the profile belongs to; null for one the platform ships. */
  readonly owner_user_id: string | null
  readonly created_at: string
}

/** Every terminology profile the signed-in user may label the console with. */
export interface TerminologyProfileListResponseJson {
  readonly profiles: readonly TerminologyProfileResponseJson[]
}

/** Every engine backend the platform knows, and whether this host can run it. */
export interface EngineBackendListResponseJson {
  readonly backends: readonly EngineBackendStatusJson[]
}
