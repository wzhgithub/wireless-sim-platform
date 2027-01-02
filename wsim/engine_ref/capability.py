"""``Engine Capability Manifest`` of the reference engine (ADR-0008).

:func:`reference_capability_manifest` is the single validation truth source for every
``ModelSpecRef`` a scenario may point at the reference engine adapter.
It declares the sixteen core ``Engine Primitive`` schemas, the four the Digital Twin adds
(waypoint routes, Doppler fast fading, PRB scheduling, an uplink granted by the station), the two
the satellite line adds (the mobility of an orbit, the channel of TR 38.811) and the three opt-in
ones of the M4 pure modules (the rain on a slant path, a digital elevation model and an
electronic-warfare profile, each built by its own builder in :mod:`wsim.engine_ref.primitives`
and refused where a slot reads a channel or a waveform), the observable state a ``Control Policy
Plugin`` may read through ``SimViewSnapshot``, the writable ``Control Knob`` definitions (value
schema, target level, ``apply_boundary``, ``dirty_graphs``) and the ``Materialized IR`` versions
the four readers accept.

Conventions
-----------
* Every model-slot parameter is optional unless the primitive is meaningless without it, so
  the official Scenario Presets (which name primitives without ``params``) compile unchanged.
  The three newer primitives follow the same rule and state their defaults in their schemas:
  ``prop.doppler_fast_fading.v1`` uses a path-loss exponent of 3.0 when none is given, and
  ``mob.waypoints.v1`` without ``waypoints_m`` holds the node where it is.
* A ``Materialized IR`` is bound to a slot either because the IR is self-describing
  (``CHANNEL_TRACE_TENSOR`` rows name both endpoints, ``DISCRETE_EVENT_STREAM`` rows name
  their canonical target) or because the plan holds exactly one IR of that kind. A slot may
  also name an IR explicitly through ``gain_grid_ir_id`` (antenna) or ``per_table_ref``.
* ``dirty_graphs`` is exact: a knob lists every graph whose edges depend on the value it
  writes and nothing else.
"""

from __future__ import annotations

from typing import Any

from wsim.contracts import (
    ApplyBoundary,
    ControlKnobSpec,
    CpuArch,
    DirtyGraphKind,
    EngineCapabilityManifest,
    KnobTargetLevel,
    MaterializedIrKind,
    PrimitiveCategory,
    PrimitiveSchema,
)
from wsim.contracts.constellation import (
    NTN_DEFAULT_K2_SLOTS,
    NTN_HARQ_PROCESS_COUNTS,
    NTN_K1_MAX_VALUES,
    NTN_K1_RANGE_SLOTS,
    NTN_K2_RANGE_SLOTS,
    NTN_K_OFFSET_RANGE_SLOTS,
    NTN_TIMING_PARAMETER,
)

#: Capability API version exported by this engine build (SemVer).
ENGINE_CAPABILITY_API = "1.0.0"
#: Identity of the engine semantics the reference engine reproduces.
NS3_BASELINE_ID = "wsim-reference-python-1.0.0"
#: Version of the adapter implementation, mixed into ``engine_image_digest``. The Digital Twin
#: added primitives, knobs, observables and checkpoints in 1.1.0: a run names the engine build
#: that made it. The satellite line's tier of links raised it to 1.2.0: in a scenario that names a
#: ``Constellation`` a reception begins when its signal arrives, a packet over a ``Transparent
#: Payload`` is judged once at the ground, and the channel of TR 38.811 judges the links between
#: the satellites and the ground (ADR-0015). The Regenerative Payload and the Inter-Satellite
#: Links (N5) raised it by nothing on their own: they are read only for a constellation whose
#: payload is regenerative, and a scenario on the ground or over a Transparent Payload gives the
#: results it gave. The timing of the radio interface raised it to 1.3.0: the beams that judge a
#: packet are read in the frame the geometry reads them in, so a scenario with satellites gives
#: other results than before, whether or not an interface declares the timing. A scenario on the
#: ground gives the results it gave; a run of any scenario that is made again receives a new run
#: id, as at each raise before (ADR-0015, "Consequences"). The two parts of the satellite line
#: were joined at this version, which is the higher of the two.
ADAPTER_VERSION = "1.3.0"
#: ``ir_schema_version`` accepted by every reader.
SUPPORTED_IR_VERSION = "1.0"

#: Path-loss exponent of ``prop.doppler_fast_fading.v1`` when its parameters name none.
DEFAULT_FADING_EXPONENT = 3.0
#: Speed of ``mob.waypoints.v1`` when its parameters name none: a walking pace, as
#: ``VenueRoute.default_speed_mps``.
DEFAULT_WAYPOINT_SPEED_MPS = 1.0
#: PRB schedulers of ``mac.prb_ofdma.v1``, by name.
PRB_SCHEDULERS = ("rr", "pf", "priority")
#: The mobility of a ``Satellite Node`` (ADR-0015): its place is the closed form of its orbit in
#: the constellation, a function of the simulation time alone.
ORBIT_MOBILITY = "mob.orbit.v1"
#: The channel of TR 38.811 between a satellite and the ground (ADR-0015, N3b), with a
#: log-distance model for the links between two nodes on the ground.
NTN_PROPAGATION = "prop.ntn_38_811.v1"
#: The environments of TR 38.811 Table 6.6.1-1 a scenario may name for the links between the
#: satellites and the ground, as ``prop.ntn_38_811.v1`` writes them.
NTN_ENVIRONMENTS: tuple[str, ...] = (
    "dense_urban",
    "urban",
    "suburban",
    "rural",
)
#: The environment ``prop.ntn_38_811.v1`` takes when a scenario names none: a park of the twin is
#: a suburb.
NTN_DEFAULT_ENVIRONMENT = "suburban"
#: The orders a station mounting ``mac.ul_grant.v1`` grants its uplink by, by name: an equal
#: round robin, and proportional fairness. The station grants no ``priority`` order: it grants
#: to the terminals that have something to send, and names none before the others.
UL_GRANT_SCHEDULERS = ("rr", "pf")
#: Identifier of the MAC by which a station grants the blocks of its uplink to its terminals.
UL_GRANT_MAC = "mac.ul_grant.v1"
#: The rain on a slant path between a station on the ground and a satellite, by ITU-R P.838-3 and
#: the reduction factor of ITU-R P.618 (M4-T02): opt-in, the parameters of
#: :mod:`wsim.engine_ref.ntn_rain` and not the channel of a link.
NTN_RAIN_PRIMITIVE = "prop.ntn_rain.v1"
#: A digital elevation model and what the ground does to a line of sight (M4-T03): opt-in, the
#: grid and the settings of :mod:`wsim.engine_ref.terrain_dem` and not the channel of a link.
TERRAIN_DEM_PRIMITIVE = "prop.terrain_dem.v1"
#: How a jammer of the electronic-warfare module fills its band (M4-T03): opt-in, one profile of
#: :data:`EW_PROFILES` with the parameters that profile reads, and not the waveform of a jammer.
EW_PROFILE_PRIMITIVE = "interf.ew_profile.v1"
#: The profiles of ``interf.ew_profile.v1``, by name, as its ``profile`` parameter names them: a
#: sweep across a band, a reaction to a detected signal, and a band about a detected signal.
EW_PROFILES: tuple[str, ...] = ("sweep", "reactive", "follower")
#: Mobility driven by an ingested ``TRAJECTORY_ATTITUDE`` data asset.
TRAJECTORY_MOBILITY = "mob.trajectory_trace.v1"
#: Stochastic Random Waypoint mobility driven by a node-scoped deterministic RNG.
RANDOM_WAYPOINT_MOBILITY = "mob.random_waypoint.v1"
#: Bursty ON/OFF traffic model driven by a flow-scoped deterministic RNG.
ON_OFF_TRAFFIC = "traffic.on_off.v1"

# --- knob ids -----------------------------------------------------------------

CENTER_FREQ_KNOB = "radio.center_freq_hz"
TX_POWER_KNOB = "radio.tx_power_dbm"
MCS_KNOB = "radio.mcs"
POINTING_KNOB = "antenna.pointing_az_deg"
POINTING_EL_KNOB = "antenna.pointing_el_deg"
BEAM_TARGET_KNOB = "antenna.beam_target"
SLOT_TABLE_KNOB = "tdma.slot_table"
NEXT_HOP_KNOB = "routing.next_hop"
JAMMER_ENABLED_KNOB = "jammer.enabled"
NODE_ENABLED_KNOB = "node.enabled"
PRB_SCHEDULER_KNOB = "mac.prb_scheduler"

#: Control frame at which ``NEXT_FRAME_BOUNDARY`` commits apply on a target that mounts no
#: TDMA MAC.
CONTROL_FRAME_DURATION_S = 0.010
CONTROL_FRAME_SLOTS = 10


def _number(**limits: Any) -> dict[str, Any]:
    return {"type": "number", **limits}


def _integer(**limits: Any) -> dict[str, Any]:
    return {"type": "integer", **limits}


def _object(properties: dict[str, Any], *, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"oneOf": [{"type": "null"}, schema]}


def _described(schema: dict[str, Any], description: str) -> dict[str, Any]:
    return {**schema, "description": description}


def _ew_profile_schema() -> dict[str, Any]:
    """The parameters of ``interf.ew_profile.v1``: those of its three profiles, in one closed
    object. ``profile`` is required, and the profile named decides which other parameters are
    asked for, written below the object as one of three branches: a sweep names its band and its
    period, a reactive jammer its dwell and a follower its bandwidth."""
    sweep = {
        "properties": {"profile": {"const": "sweep"}},
        "required": ["profile", "band_low_hz", "band_high_hz", "sweep_period_s"],
    }
    reactive = {
        "properties": {"profile": {"const": "reactive"}},
        "required": ["profile", "dwell_s"],
    }
    follower = {
        "properties": {"profile": {"const": "follower"}},
        "required": ["profile", "jam_bandwidth_hz"],
    }
    return {
        **_object(
            {
                "profile": {
                    "enum": list(EW_PROFILES),
                    "description": "How the jammer fills its band (wsim.engine_ref.military_ew):"
                    " sweep, a band of a fixed width whose place rises across a wider band;"
                    " reactive, on the air from a delay after a signal is detected; follower, a"
                    " band about where a detected signal is believed to be. The parameters the"
                    " profile named reads are required with it.",
                },
                "band_low_hz": _number(
                    minimum=0,
                    description="The lower edge of the band a sweep crosses, in hertz.",
                ),
                "band_high_hz": _number(
                    exclusiveMinimum=0,
                    description="The upper edge of the band a sweep crosses, in hertz; above the"
                    " lower edge.",
                ),
                "sweep_bandwidth_hz": _number(
                    exclusiveMinimum=0,
                    description="The width of the band a sweep fills at an instant, in hertz; no"
                    " wider than the band it crosses. The whole width of that band when omitted,"
                    " which fills it without moving.",
                ),
                "sweep_period_s": _number(
                    exclusiveMinimum=0,
                    description="The time in which a sweep rises across its band and returns to its"
                    " bottom, in seconds.",
                ),
                "reaction_delay_s": _number(
                    minimum=0,
                    description="How long a reactive jammer takes to react to a detected signal, in"
                    " seconds; 0 when omitted.",
                ),
                "dwell_s": _number(
                    exclusiveMinimum=0,
                    description="How long a reactive jammer stays on the air once it reacts, in"
                    " seconds.",
                ),
                "jam_bandwidth_hz": _number(
                    exclusiveMinimum=0,
                    description="The width of the band a follower fills, in hertz.",
                ),
                "tracking_error_hz": _number(
                    description="How far a follower believes the detected signal to be from"
                    " where it is, in hertz; 0 when omitted.",
                ),
            },
            required=("profile",),
        ),
        "description": "Opt-in: the parameters of a profile of the electronic-warfare module,"
        " built by wsim.engine_ref.primitives.build_ew_profile. Not the waveform of a jammer of a"
        " run: the engine refuses it in a slot that reads a waveform.",
        "allOf": [{"oneOf": [sweep, reactive, follower]}],
    }


def _vector3(**limits: Any) -> dict[str, Any]:
    """A point or a vector in metres: three numbers, ``x``, ``y`` and ``z``."""
    return {"type": "array", "items": _number(**limits), "minItems": 3, "maxItems": 3}


_EMPTY_OBJECT = _object({})


def _ntn_timing_schema() -> dict[str, Any]:
    """The timing of the radio interface of Release 17 a Radio Interface declares for a scenario
    that names a ``Constellation`` (ADR-0015, "The timing of the radio interface"). Every field is
    optional: one left out is taken from the constellation, then from the orbit and the sets of
    Release 17. The compiler refuses the parameter where the scenario names no constellation."""
    return _object(
        {
            "k_offset_slots": _integer(
                minimum=NTN_K_OFFSET_RANGE_SLOTS[0],
                maximum=NTN_K_OFFSET_RANGE_SLOTS[1],
                description="The scheduling offset K_offset of every beam, in slots of 1 ms"
                " (cellSpecificKoffset-r17, TS 38.331). When omitted it is the least number of"
                " slots that covers the round trip between the gateway and the reference point"
                " of the beam the terminal stands in.",
            ),
            "k1_slots": {
                "type": "array",
                "items": _integer(minimum=NTN_K1_RANGE_SLOTS[0], maximum=NTN_K1_RANGE_SLOTS[1]),
                "minItems": 1,
                "maxItems": NTN_K1_MAX_VALUES,
                "description": "The HARQ-ACK timing K1 the terminal may be given, in slots: a"
                " value of dl-DataToUL-ACK (0 to 15) or of dl-DataToUL-ACK-v1700 (16 to 31),"
                " the two sets TS 38.331 keeps for a non-terrestrial network. [1] when omitted.",
            },
            "k2_slots": {
                "type": "array",
                "items": _integer(minimum=NTN_K2_RANGE_SLOTS[0], maximum=NTN_K2_RANGE_SLOTS[1]),
                "minItems": 1,
                "maxItems": 16,
                "description": "The PUSCH timing K2 a grant may name, in slots (TS 38.214 Table"
                f" 6.1.2.1.1-2). {list(NTN_DEFAULT_K2_SLOTS)} when omitted.",
            },
            "harq_processes": {
                "enum": list(NTN_HARQ_PROCESS_COUNTS),
                "description": "The HARQ processes in flight: of the uplink for a terminal, sixteen"
                " or thirty-two (nrofHARQ-ProcessesForPUSCH-r17, TS 38.214 clause 6.1), and of the"
                " downlink for a gateway (nrofHARQ-ProcessesForPDSCH, TS 38.214 clause 5.1). When"
                " omitted, sixteen on the uplink and eight on the downlink.",
            },
            "feedback_disabled_processes": {
                "type": "array",
                "items": _integer(minimum=0, maximum=31),
                "maxItems": 32,
                "description": "The HARQ processes whose feedback is switched off, by number from"
                " zero (downlinkHARQ-FeedbackDisabled-r17, TS 38.331): a transport block on one of"
                " them holds it no longer than its slot, and a lost one is repeated by the radio"
                " link control after the round trip. An empty list, as an omitted field, switches"
                " none off.",
            },
            "half_duplex_guard_s": _number(
                minimum=0,
                description="The time the interface keeps between a reception and a transmission"
                " on it, in seconds. 13.0 microseconds when omitted: the transition time N_Rx-Tx"
                " and N_Tx-Rx of FR1 (TS 38.211 Table 4.3.2-3).",
            ),
        }
    )


_FRAME_FIELDS: dict[str, Any] = {
    "frame_duration_s": _number(exclusiveMinimum=0),
    "slots_per_frame": _integer(minimum=1),
}


def _slot_table_schema() -> dict[str, Any]:
    """Value of ``tdma.slot_table``: a TDMA frame structure plus the TX slots of one interface."""
    return _object(
        {
            **_FRAME_FIELDS,
            "tx_slots": {
                "type": "array",
                "items": _integer(minimum=0),
                "uniqueItems": True,
                "description": "Slot indices (within the frame) in which the interface may"
                " transmit. An empty list leaves the interface without a transmit slot.",
            },
        },
        required=("frame_duration_s", "slots_per_frame", "tx_slots"),
    )


_PRIMITIVES: tuple[PrimitiveSchema, ...] = (
    PrimitiveSchema(
        primitive_id="mac.tdma.v1",
        category=PrimitiveCategory.MAC,
        version="1.0.0",
        params_json_schema=_object(
            {
                **_FRAME_FIELDS,
                "tx_slots": _nullable(
                    {
                        "type": "array",
                        "items": _integer(minimum=0),
                        "uniqueItems": True,
                        "description": "Slot indices this interface transmits in; null assigns"
                        " them automatically (interface rank modulo slots_per_frame).",
                    }
                ),
                "max_tx_attempts": _integer(
                    minimum=1, description="ARQ attempts per hop before the packet is abandoned."
                ),
                "harq_combining": {
                    "enum": ["none", "chase", "ir"],
                    "description": "Opt-in HARQ soft combining across retries (none by default).",
                },
                "max_queue_packets": _nullable(
                    _integer(
                        minimum=1, description="Opt-in bounded TX queue depth; null is unbounded."
                    )
                ),
                "eesm_beta_profile": {
                    "enum": ["legacy_unity", "nr_3gpp"],
                    "description": "Opt-in EESM beta profile (legacy_unity by default).",
                },
                "use_nr_mcs_table": {
                    "type": "boolean",
                    "description": "Opt-in 3GPP TS 38.214 NR MCS bitrate & waterfall PER curve.",
                },
                NTN_TIMING_PARAMETER: _ntn_timing_schema(),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="mac.csma.v1",
        category=PrimitiveCategory.MAC,
        version="1.0.0",
        params_json_schema=_object(
            {
                "slot_s": _number(exclusiveMinimum=0, description="Backoff slot duration."),
                "contention_window_slots": _integer(minimum=1),
                "cca_threshold_i_over_n_db": _number(
                    description="Clear-channel assessment threshold relative to the thermal noise"
                    " of the sensing Radio Interface."
                ),
                "max_tx_attempts": _integer(
                    minimum=1, description="ARQ attempts per hop before the packet is abandoned."
                ),
                "enable_beb": {
                    "type": "boolean",
                    "description": "Opt-in Binary Exponential Backoff on contention/retry.",
                },
                "cw_max_slots": _integer(
                    minimum=1,
                    description="Maximum contention window in slots when enable_beb is true.",
                ),
                "harq_combining": {
                    "enum": ["none", "chase", "ir"],
                    "description": "Opt-in HARQ soft combining across retries.",
                },
                "max_queue_packets": _nullable(_integer(minimum=1)),
                "eesm_beta_profile": {"enum": ["legacy_unity", "nr_3gpp"]},
                "use_nr_mcs_table": {"type": "boolean"},
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="mac.tx_only.v1",
        category=PrimitiveCategory.MAC,
        version="1.0.0",
        params_json_schema=_EMPTY_OBJECT,
    ),
    PrimitiveSchema(
        primitive_id="prop.log_distance.v1",
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_object(
            {
                "exponent": _number(minimum=1.0, maximum=6.0, description="Path-loss exponent."),
                "reference_distance_m": _number(exclusiveMinimum=0),
                "reference_loss_db": _nullable(
                    _number(
                        description="Path loss at the reference distance; null uses free space at"
                        " the transmitter frequency."
                    )
                ),
                "acir_db": _nullable(
                    _number(
                        minimum=0.0,
                        description="Opt-in Adjacent-Channel Interference Ratio (dB); null keeps"
                        " strictly co-channel overlap.",
                    )
                ),
            },
            required=("exponent",),
        ),
    ),
    PrimitiveSchema(
        primitive_id="mac.prb_ofdma.v1",
        category=PrimitiveCategory.MAC,
        version="1.0.0",
        params_json_schema=_object(
            {
                "slot_duration_s": _number(
                    minimum=1e-4,
                    description="Length of one scheduling slot; 1 ms. A tenth of a millisecond is"
                    " the shortest accepted.",
                ),
                "total_prbs": _integer(
                    minimum=1,
                    description="Physical Resource Blocks the interface divides each slot into.",
                ),
                "scheduler": {
                    "enum": list(PRB_SCHEDULERS),
                    "description": "rr serves the queued links in turn, pf favours the link whose"
                    " recent SINR promises the most bits per unit of its average throughput, and"
                    " priority serves the nodes named in priority_node_ids first.",
                },
                "priority_node_ids": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "description": "Nodes the priority scheduler serves before every other.",
                },
                "max_tx_attempts": _integer(
                    minimum=1, description="ARQ attempts per hop before the packet is abandoned."
                ),
                "ofdma_mode": {
                    "enum": ["tdma_legacy", "subband_concurrent"],
                    "description": "Opt-in frequency-domain sub-band concurrent PRB OFDMA.",
                },
                "harq_combining": {"enum": ["none", "chase", "ir"]},
                "max_queue_packets": _nullable(_integer(minimum=1)),
                "eesm_beta_profile": {"enum": ["legacy_unity", "nr_3gpp"]},
                "use_nr_mcs_table": {"type": "boolean"},
                NTN_TIMING_PARAMETER: _ntn_timing_schema(),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id=UL_GRANT_MAC,
        category=PrimitiveCategory.MAC,
        version="1.0.0",
        params_json_schema=_object(
            {
                "slot_duration_s": _number(
                    minimum=1e-4,
                    description="Length of one scheduling slot of the station that grants the"
                    " uplink; 1 ms. A tenth of a millisecond is the shortest accepted. A terminal"
                    " that mounts the MAC sends nothing of its own accord, so the slot is the"
                    " station's alone.",
                ),
                "total_prbs": _integer(
                    minimum=1,
                    description="Physical Resource Blocks the station divides each slot into.",
                ),
                "slot_offset_s": _number(
                    minimum=0,
                    description="Where the station's slot grid starts, in seconds; 0. Cells that"
                    " share a channel stagger their grids by it, so that the grants of one do not"
                    " all begin on the same symbols as the grants of another.",
                ),
                "scheduler": {
                    "enum": list(UL_GRANT_SCHEDULERS),
                    "description": "The order the station grants its blocks in: rr offers them to"
                    " the terminals that have something to send in turn, alike over each pass and"
                    " each slot, so that the spare room of a slot is theirs in turn too, and pf"
                    " favours the terminal whose recent SINR promises the most bits per unit of its"
                    " average throughput.",
                },
                "max_tx_attempts": _integer(
                    minimum=1, description="ARQ attempts per hop before the packet is abandoned."
                ),
                "harq_combining": {"enum": ["none", "chase", "ir"]},
                "max_queue_packets": _nullable(_integer(minimum=1)),
                "eesm_beta_profile": {"enum": ["legacy_unity", "nr_3gpp"]},
                "use_nr_mcs_table": {"type": "boolean"},
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="prop.free_space.v1",
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_object({"acir_db": _nullable(_number(minimum=0.0))}),
    ),
    PrimitiveSchema(
        primitive_id="prop.passthrough.v1",
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_object(
            {
                "interference_coupling_exponent": _nullable(
                    _number(
                        minimum=1.0,
                        maximum=6.0,
                        description="Log-distance exponent used only for interference coupling"
                        " between pairs the channel trace does not cover. null (the default) leaves"
                        " such pairs without a loss authority, which is rejected when they overlap"
                        " in band.",
                    )
                ),
                "interference_coupling_reference_distance_m": _number(exclusiveMinimum=0),
                "interference_coupling_reference_loss_db": _nullable(_number()),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="prop.doppler_fast_fading.v1",
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_object(
            {
                "exponent": _number(
                    minimum=1.0, maximum=6.0, description="Path-loss exponent; 3.0 when omitted."
                ),
                "reference_distance_m": _number(exclusiveMinimum=0),
                "reference_loss_db": _nullable(
                    _number(
                        description="Path loss at the reference distance; null uses free space at"
                        " the transmitter frequency."
                    )
                ),
                "k_factor_db": _number(
                    description="Rician K-factor of the fast fading. At or below -30 dB the fading"
                    " is Rayleigh, with no line-of-sight component."
                ),
                "coherence_scale": _number(
                    exclusiveMinimum=0,
                    description="How many times longer the channel keeps its state than under the"
                    " classical model: the fading varies at the Doppler frequency divided by this.",
                ),
                "acir_db": _nullable(_number(minimum=0.0)),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id=NTN_PROPAGATION,
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        # The band, the antenna and the count of beams are not parameters: a link with a satellite
        # reads them from the constellation its scenario names, and its geometry from the run.
        params_json_schema=_object(
            {
                "environment": {
                    "enum": list(NTN_ENVIRONMENTS),
                    "description": "Where the terminals on the ground stand, as TR 38.811 Table"
                    " 6.6.1-1 names its scenarios; it sets the probability of line of sight, the"
                    " shadowing and the clutter loss of a link between a satellite and the ground."
                    f" {NTN_DEFAULT_ENVIRONMENT} when omitted.",
                },
                "rain_rate_mm_h": _number(
                    minimum=0,
                    description="Rain rate exceeded 0.01 percent of the time where the terminal"
                    " stands, in mm/h; the attenuation of rain is added on a link above 6 GHz. 0,"
                    " the default, is the clear sky the report takes as its baseline.",
                ),
                "scintillation": {
                    "type": "boolean",
                    "description": "Count the scintillations of TR 38.811 clause 6.6.6: the"
                    " ionospheric loss below 6 GHz and the tropospheric loss from 6 GHz up. Off by"
                    " default, as in the coupling loss the report calibrates.",
                },
                "terrestrial_exponent": _number(
                    minimum=1.0,
                    maximum=6.0,
                    description="Path-loss exponent of a link between two"
                    " nodes on the ground; 3.0 when omitted.",
                ),
                "terrestrial_reference_distance_m": _number(exclusiveMinimum=0),
                "terrestrial_reference_loss_db": _nullable(
                    _number(
                        description="Path loss of a link on the ground at the reference distance;"
                        " null uses free space at the transmitter frequency."
                    )
                ),
                "acir_db": _nullable(_number(minimum=0.0)),
                "handover_interruption_s": _number(
                    minimum=0.0,
                    description="Opt-in satellite handover interruption duration in seconds.",
                ),
                "forward_uplink_interference": {
                    "type": "boolean",
                    "description": "Opt-in transparent transponder uplink interference forwarding.",
                },
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="ant.isotropic.v1",
        category=PrimitiveCategory.ANTENNA,
        version="1.0.0",
        params_json_schema=_EMPTY_OBJECT,
    ),
    PrimitiveSchema(
        primitive_id="ant.directional.v1",
        category=PrimitiveCategory.ANTENNA,
        version="1.0.0",
        params_json_schema=_object(
            {
                "pointing_az_deg": _number(minimum=0.0, maximum=360.0),
                "pointing_el_deg": _number(minimum=-90.0, maximum=90.0),
                "max_gain_db": _number(description="Peak gain of the built-in parabolic pattern."),
                "beamwidth_3db_deg": _number(exclusiveMinimum=0.0, exclusiveMaximum=180.0),
                "front_to_back_db": _number(minimum=0.0),
                "gain_grid_ir_id": _nullable(
                    {
                        "type": "string",
                        "minLength": 1,
                        "description": "ir_id of an ANTENNA_GAIN_GRID Materialized IR; null binds"
                        " the plan's only antenna grid when there is exactly one.",
                    }
                ),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="mob.static.v1",
        category=PrimitiveCategory.MOBILITY,
        version="1.0.0",
        params_json_schema=_EMPTY_OBJECT,
    ),
    PrimitiveSchema(
        primitive_id="mob.linear.v1",
        category=PrimitiveCategory.MOBILITY,
        version="1.0.0",
        params_json_schema=_object(
            {
                "velocity_mps": {
                    "type": "array",
                    "items": _number(),
                    "minItems": 3,
                    "maxItems": 3,
                }
            },
            required=("velocity_mps",),
        ),
    ),
    PrimitiveSchema(
        primitive_id="mob.waypoints.v1",
        category=PrimitiveCategory.MOBILITY,
        version="1.0.0",
        params_json_schema=_object(
            {
                "waypoints_m": {
                    "type": "array",
                    "minItems": 2,
                    "items": _vector3(),
                    "description": "The corners of the route, each as [x, y, z] in metres from"
                    " the node's position_m. Without them the node holds its position.",
                },
                "speed_mps": _number(minimum=0, description="Ground speed along the route."),
                "closed_loop": {
                    "type": "boolean",
                    "description": (
                        "Return from the last corner to the first and go round again, instead of"
                        " holding at the last corner."
                    ),
                },
                "dwell_s": {
                    "type": "number",
                    "minimum": 0,
                    "description": (
                        "Time the node stands at each corner before setting out on the next leg."
                    ),
                },
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id=ORBIT_MOBILITY,
        category=PrimitiveCategory.MOBILITY,
        version="1.0.0",
        params_json_schema=_object(
            {
                "orbit_model": {
                    "enum": ["circular", "j2"],
                    "description": "Opt-in orbit propagator: circular or J2 secular precession.",
                },
                "ephemeris_asset_id": _nullable(
                    {
                        "type": "string",
                        "minLength": 1,
                        "description": "Opt-in EPHEMERIS data asset id for sampled trajectories.",
                    }
                ),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id=TRAJECTORY_MOBILITY,
        category=PrimitiveCategory.MOBILITY,
        version="1.0.0",
        params_json_schema=_object(
            {
                "asset_id": _nullable(
                    {
                        "type": "string",
                        "minLength": 1,
                        "description": "Asset id of a bound TRAJECTORY_ATTITUDE asset; null binds"
                        " the plan's only trajectory asset or holds the initial position.",
                    }
                ),
                "relative_to_origin": {
                    "type": "boolean",
                    "description": "Add trace coordinates to node's initial position_m.",
                },
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id=RANDOM_WAYPOINT_MOBILITY,
        category=PrimitiveCategory.MOBILITY,
        version="1.0.0",
        params_json_schema=_object(
            {
                "bounds_m": {
                    "type": "array",
                    "items": _number(),
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "[min_x, max_x, min_y, max_y] roaming box in metres.",
                },
                "min_speed_mps": _number(
                    exclusiveMinimum=0,
                    description="Minimum leg speed in m/s (default 0.5).",
                ),
                "max_speed_mps": _number(
                    exclusiveMinimum=0,
                    description="Maximum leg speed in m/s (default 2.0).",
                ),
                "pause_s": _number(
                    minimum=0,
                    description="Pause duration at each waypoint in seconds (default 1.0).",
                ),
                "relative_to_origin": {
                    "type": "boolean",
                    "description": "Interpret bounds_m relative to node's initial position_m.",
                },
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="traffic.cbr.v1",
        category=PrimitiveCategory.TRAFFIC,
        version="1.0.0",
        params_json_schema=_object(
            {"rate_pps": _number(exclusiveMinimum=0)}, required=("rate_pps",)
        ),
    ),
    PrimitiveSchema(
        primitive_id="traffic.poisson.v1",
        category=PrimitiveCategory.TRAFFIC,
        version="1.0.0",
        params_json_schema=_object(
            {"rate_pps": _number(exclusiveMinimum=0)}, required=("rate_pps",)
        ),
    ),
    PrimitiveSchema(
        primitive_id=ON_OFF_TRAFFIC,
        category=PrimitiveCategory.TRAFFIC,
        version="1.0.0",
        params_json_schema=_object(
            {
                "rate_pps": _number(
                    exclusiveMinimum=0,
                    description="Packet rate during ON bursts in packets/s (default 10.0).",
                ),
                "on_duration_s": _number(
                    exclusiveMinimum=0,
                    description="Mean or fixed ON burst duration in seconds (default 1.0).",
                ),
                "off_duration_s": _number(
                    minimum=0,
                    description="Mean or fixed OFF silent duration in seconds (default 1.0).",
                ),
                "distribution": {
                    "enum": ["exponential", "deterministic"],
                    "description": "Distribution of ON/OFF durations (default exponential).",
                },
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="jammer.barrage.v1",
        category=PrimitiveCategory.JAMMER,
        version="1.0.0",
        params_json_schema=_EMPTY_OBJECT,
    ),
    PrimitiveSchema(
        primitive_id="jammer.pulsed.v1",
        category=PrimitiveCategory.JAMMER,
        version="1.0.0",
        params_json_schema=_object(
            {
                "pulse_period_s": _number(exclusiveMinimum=0),
                "duty_cycle": _number(exclusiveMinimum=0.0, exclusiveMaximum=1.0),
            },
            required=("pulse_period_s", "duty_cycle"),
        ),
    ),
    PrimitiveSchema(
        primitive_id="fault.node_outage.v1",
        category=PrimitiveCategory.FAULT,
        version="1.0.0",
        params_json_schema=_object(
            {
                "start_s": _number(minimum=0.0),
                "end_s": _nullable(_number(minimum=0.0)),
            }
        ),
    ),
    PrimitiveSchema(
        primitive_id="fault.link_outage.v1",
        category=PrimitiveCategory.FAULT,
        version="1.0.0",
        params_json_schema=_object(
            {
                "start_s": _number(minimum=0.0),
                "end_s": _nullable(_number(minimum=0.0)),
            }
        ),
    ),
    # The three opt-in primitives of the M4 pure modules (M4-T05). Each is built by its own
    # builder in wsim.engine_ref.primitives; a slot that reads a channel or a waveform refuses
    # them, so nothing is simulated as if one of them were what the slot reads.
    PrimitiveSchema(
        primitive_id=NTN_RAIN_PRIMITIVE,
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_described(
            _object(
                {
                    "rain_rate_mm_h": _number(
                        minimum=0,
                        maximum=500,
                        description="Rain rate exceeded 0.01 percent of the time where the station"
                        " stands, in mm/h, read by the power law of ITU-R P.838-3. 0, the clear"
                        " sky, when omitted.",
                    ),
                    "rain_height_km": _number(
                        minimum=0,
                        description="The height of the rain above the ground, in km; 3 when"
                        " omitted.",
                    ),
                    "station_height_km": _number(
                        minimum=0,
                        description="The height of the station above the ground, in km. At or above"
                        " the rain height the rain counts for nothing; 0 when omitted.",
                    ),
                    "polarization_tilt_deg": _number(
                        description="The tilt of the polarisation the coefficients of ITU-R P.838-3"
                        " are blended by: 0 is horizontal, 90 vertical and 45, when omitted,"
                        " circular.",
                    ),
                }
            ),
            "Opt-in: the parameters of the rain on a slant path between a station on the ground and"
            " a satellite (wsim.engine_ref.ntn_rain), built by"
            " wsim.engine_ref.primitives.build_ntn_rain. Not the channel of a link: the engine"
            " refuses it in a slot that reads a channel.",
        ),
    ),
    PrimitiveSchema(
        primitive_id=TERRAIN_DEM_PRIMITIVE,
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_described(
            _object(
                {
                    "dem": _object(
                        {
                            "elevations_m": {
                                "type": "array",
                                "minItems": 1,
                                "items": {
                                    "type": "array",
                                    "minItems": 1,
                                    "items": _number(),
                                },
                                "description": "The height of the ground at each sample of the"
                                " grid, in metres, as rows of equal length:"
                                " elevations_m[row][column] is the sample at origin_xy_m + (column,"
                                " row) * step_m.",
                            },
                            "origin_xy_m": {
                                "type": "array",
                                "items": _number(),
                                "minItems": 2,
                                "maxItems": 2,
                                "description": "Where the first sample stands, as [x, y] in"
                                " metres.",
                            },
                            "step_m": _number(
                                exclusiveMinimum=0,
                                description="The distance between two neighbouring samples of the"
                                " grid, in metres.",
                            ),
                            "nodata": _nullable(
                                _number(
                                    description="The height that marks a sample with no height of"
                                    " its own, where the ground is not read; null, when omitted,"
                                    " marks none."
                                )
                            ),
                        },
                        required=("elevations_m", "origin_xy_m", "step_m"),
                    ),
                    "k_factor": _number(
                        exclusiveMinimum=0,
                        description="The factor by which the Earth is taken to be more effective"
                        " than its radius under the ground of a line of sight. 4/3, the standard"
                        " atmosphere, when omitted.",
                    ),
                    "num_samples": _integer(
                        minimum=2,
                        description="The evenly spaced interior points a path is read at, besides"
                        " every point where it crosses a line of the grid; 64 when omitted.",
                    ),
                },
                required=("dem",),
            ),
            "Opt-in: a digital elevation model and how a line of sight is read over it"
            " (wsim.engine_ref.terrain_dem), built by"
            " wsim.engine_ref.primitives.build_terrain_dem. Not the channel of a link: the engine"
            " refuses it in a slot that reads a channel.",
        ),
    ),
    PrimitiveSchema(
        primitive_id=EW_PROFILE_PRIMITIVE,
        category=PrimitiveCategory.JAMMER,
        version="1.0.0",
        params_json_schema=_ew_profile_schema(),
    ),
)

#: Observables a control policy can read. The numeric ones populate ``SimViewSnapshot.node_metrics``
#: and the rest populate ``SimViewSnapshot.extra``: a station table or a node id is not a number.
OBSERVABLES: dict[str, dict[str, Any]] = {
    "sinr_db": _number(description="Most recent effective SINR adjudicated at the target."),
    "interference_dbm": _number(description="Interference power of that most recent adjudication."),
    "noise_dbm": _number(description="Noise floor of that most recent adjudication."),
    "rx_power_dbm": _number(description="Wanted-signal power of that most recent adjudication."),
    "queue_depth": _integer(minimum=0, description="Packets waiting for transmission."),
    "packet_error_ratio": _number(
        minimum=0.0, maximum=1.0, description="Share of adjudicated receptions that failed."
    ),
    "center_freq_hz": _number(exclusiveMinimum=0),
    "tx_power_dbm": _number(),
    "logical_neighbors": _integer(
        minimum=0, description="Radio Interfaces linked to the target by a Logical Link."
    ),
    "interference_couplings": _integer(
        minimum=0,
        description="Transmitters coupled to the target in the Interference Coupling graph.",
    ),
    "neighbor_rsrp_dbm": {
        "type": "object",
        "additionalProperties": _number(),
        "description": "In ``extra``: reference-signal power, in dBm, of every Base Station the"
        " node hears, by station node id. An empty object for a node that measures nothing.",
    },
    "serving_node_id": _nullable(
        {
            "type": "string",
            "minLength": 1,
            "description": "In ``extra``: the node's Serving Base Station, or null when it has"
            " none.",
        }
    ),
    "prb_used": _integer(
        minimum=0,
        description="Physical Resource Blocks allocated in the slot an interface last scheduled.",
    ),
    "prb_utilization": _number(
        minimum=0.0,
        maximum=1.0,
        description="Share of an interface's Physical Resource Blocks that its last slot"
        " allocated.",
    ),
    "position_m": {
        **_vector3(),
        "description": "In ``extra``: where the node is, as [x, y, z] in metres.",
    },
    "velocity_mps": {
        **_vector3(),
        "description": "In ``extra``: how the node moves, as [vx, vy, vz] in metres per second.",
    },
    # Satellites (ADR-0015): what a node on the ground observes of each Satellite Node it is
    # linked to and of each one visible from it, by satellite node id. The Carrier Doppler Shift
    # is signed and apart from the Doppler Spread of fast fading, which ``neighbor_doppler_hz``
    # carries as it always did.
    "satellite_elevation_deg": {
        "type": "object",
        "additionalProperties": _number(minimum=-90.0, maximum=90.0),
        "description": "In ``extra``: the elevation of each satellite the node observes, in"
        " degrees above its horizon; negative while the satellite is below it.",
    },
    "satellite_slant_range_m": {
        "type": "object",
        "additionalProperties": _number(minimum=0.0),
        "description": "In ``extra``: the length of the line of sight from the node to each"
        " satellite it observes, in metres.",
    },
    "satellite_one_way_delay_s": {
        "type": "object",
        "additionalProperties": _number(minimum=0.0),
        "description": "In ``extra``: the time a signal takes from the node to each satellite it"
        " observes, in seconds: the slant range over the speed of light.",
    },
    "satellite_carrier_doppler_shift_hz": {
        "type": "object",
        "additionalProperties": _number(),
        "description": "In ``extra``: the Carrier Doppler Shift of the link to each satellite the"
        " node observes, in hertz, for the carrier of the node's Radio Interface on its service"
        " link: positive while the range closes, negative while it opens.",
    },
    "satellite_carrier_doppler_residual_hz": {
        "type": "object",
        "additionalProperties": _number(),
        "description": "In ``extra``: what remains of the Carrier Doppler Shift on the link to each"
        " satellite the node is linked to after the terminal's compensation, in hertz, for the"
        " carrier of the node's own Radio Interface on that link. It is the scenario's"
        " ``doppler_residual_hz``, zero unless the scenario sets it (ADR-0015, 'Delay and"
        " Doppler').",
    },
    "satellite_visible": {
        "type": "object",
        "additionalProperties": {"type": "boolean"},
        "description": "In ``extra``: whether the node sees each satellite it observes — at or"
        " above the constellation's minimum elevation, with the Earth not between them.",
    },
    # The satellites a node observes are those it is linked to and those visible from it (the
    # engine's rule for which are sampled is in wsim.engine_ref.satellites).
    "satellite_rx_power_dbm": {
        "type": "object",
        "additionalProperties": _number(),
        "description": "In ``extra``: the power, in dBm, the node receives on the downlink from"
        " each satellite it observes, under a clear sky in line of sight, by the channel and the"
        " link"
        " budget of TR 38.811 and TR 38.821 for the constellation's band: the satellite's EIRP"
        " density over the node's channel — which holds the gain of the satellite's antenna — the"
        " gain of the beam the node stands in about that gain, the free space"
        " loss, the gases and the scintillations, and the gain of the terminal's antenna. A"
        " satellite in no beam of which the node stands is left out.",
    },
    "satellite_beam_index": {
        "type": "object",
        "additionalProperties": _integer(minimum=0),
        "description": "In ``extra``: the Beam of each satellite the node observes whose cell holds"
        " the node, the central beam being 0. A satellite in no beam of which the node stands is"
        " left out.",
    },
    "serving_satellite_node_id": _nullable(
        {
            "type": "string",
            "minLength": 1,
            "description": "In ``extra``: the Satellite Node that serves the node — the one a"
            " routing.next_hop override names and a Logical Link joins it to, or else the first"
            " satellite its links name — or null when none does.",
        }
    ),
    "beam_handover_count": _integer(
        minimum=0,
        description="In ``extra``: how many Cell Handovers by beam the node has had — passages"
        " from one Beam of its serving satellite to the next, as the beams sweep over it — counted"
        " apart from its Satellite Handovers.",
    ),
    "satellite_handover_count": _integer(
        minimum=0,
        description="In ``extra``: how many Satellite Handovers the node has had — changes of the"
        " Satellite Node that serves it — counted apart from its changes of beam.",
    ),
    # The timing of the radio interface (Release 17; ADR-0015, "The timing of the radio interface").
    # Read by a Radio Interface that declares the timing under ``ntn_timing`` of its MAC primitive.
    # The two parts of the satellite line, joined: these observables, and those of the Regenerative
    # Payload that follow, are declared side by side.
    "satellite_timing_advance_s": {
        "type": "object",
        "additionalProperties": _number(minimum=0.0),
        "description": "In ``extra``: the timing advance the node computes over each satellite it"
        " is linked to, in seconds: the time by which it starts an uplink frame before the"
        " downlink frame of the same number (TS 38.211 clause 4.3.1). Twice the round trip of"
        " its path, the constant N_TA,offset and the residual the scenario declares.",
    },
    "satellite_timing_advance_common_s": {
        "type": "object",
        "additionalProperties": _number(minimum=0.0),
        "description": "In ``extra``: the common component of the timing advance over each"
        " satellite, in seconds: the round trip of the Feeder Link between the gateway and the"
        " satellite (N_TA,adjcommon; TS 38.213 clause 4.2), the same for every terminal of the"
        " beam.",
    },
    "satellite_timing_advance_specific_s": {
        "type": "object",
        "additionalProperties": _number(minimum=0.0),
        "description": "In ``extra``: the node's own component of the timing advance over each"
        " satellite, in seconds: the round trip of its Service Link, computed from its position and"
        " the satellite's ephemeris (N_TA,adjUE; TS 38.213 clause 4.2).",
    },
    "satellite_timing_advance_residual_s": {
        "type": "object",
        "additionalProperties": _number(),
        "description": "In ``extra``: what remains of the timing advance over each satellite after"
        " the node's compensation, in seconds: the scenario's timing_advance_residual_s, zero"
        " unless it sets one.",
    },
    "satellite_k_offset_slots": {
        "type": "object",
        "additionalProperties": _integer(minimum=1),
        "description": "In ``extra``: the scheduling offset K_offset of the beam of each satellite"
        " the node stands in, in slots (cellSpecificKoffset-r17, TS 38.331): the declared one,"
        " or the least number of slots that covers the round trip between the gateway and the"
        " reference point of the beam.",
    },
    "harq_processes_busy": _integer(
        minimum=0,
        description="In ``extra``: how many of the node's uplink HARQ processes hold a transport"
        " block whose feedback has not come back.",
    ),
    "harq_feedback_wait_s": _number(
        minimum=0.0,
        description="In ``extra``: the seconds so far in which the node had a transport block to"
        " send and could send none, every HARQ process of its uplink awaiting a feedback.",
    ),
    # The Regenerative Payload (ADR-0015): the rule of routing over the Inter-Satellite Links,
    # read for each satellite the node is linked to, by satellite node id; left out for a
    # transparent constellation.
    "satellite_feeder_hops": {
        "type": "object",
        "additionalProperties": _integer(minimum=0),
        "description": "In ``extra``: for each satellite the node is linked to, how many"
        " Inter-Satellite Links the best route from it to a Feeder Station crosses at this instant"
        " — nought when it has one in its sight — by the rule of the constellation: the fewest"
        " hops, and among equal counts the least delay. A satellite that reaches no Feeder Station"
        " is left out: it carries nothing for the node.",
    },
    "satellite_route_delay_s": {
        "type": "object",
        "additionalProperties": _number(minimum=0.0),
        "description": "In ``extra``: for each satellite the node is linked to, the time a signal"
        " takes from the satellite to the Feeder Station its route heads for, in seconds: the sum"
        " of the delays of the legs of the route.",
    },
}

_NEXT_HOP_VALUE = _object(
    {
        "dst_node_id": {
            "type": "string",
            "minLength": 1,
            "description": "The final destination of the packets the override routes, or '*' for"
            " every destination: a handover moves all of a terminal's traffic together.",
        },
        "next_hop_node_id": _nullable(
            {
                "type": "string",
                "minLength": 1,
                "description": "The neighbour the packets go to next; null clears the override.",
            }
        ),
        "reason": {
            "type": "string",
            "description": "Why the route changes. A new Serving Base Station is recorded as a Cell"
            " Handover carrying this reason.",
        },
    },
    required=("dst_node_id", "next_hop_node_id"),
)


def _knob(
    knob_id: str,
    level: KnobTargetLevel,
    boundary: ApplyBoundary,
    dirty: tuple[DirtyGraphKind, ...],
    value_schema: dict[str, Any],
) -> ControlKnobSpec:
    return ControlKnobSpec(
        knob_id=knob_id,
        value_json_schema=value_schema,
        target_level=level,
        apply_boundary=boundary,
        dirty_graphs=dirty,
    )


_KNOBS: tuple[ControlKnobSpec, ...] = (
    _knob(
        CENTER_FREQ_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
        _number(exclusiveMinimum=0),
    ),
    _knob(
        TX_POWER_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
        _number(),
    ),
    _knob(
        MCS_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.NONE,),
        _integer(minimum=0),
    ),
    _knob(
        POINTING_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
        _number(minimum=0.0, maximum=360.0),
    ),
    _knob(
        POINTING_EL_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
        _number(minimum=-90.0, maximum=90.0),
    ),
    _knob(
        BEAM_TARGET_KNOB,
        KnobTargetLevel.NODE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
        _nullable(
            _object(
                {
                    "target_position_m": _vector3(),
                    "max_off_nadir_deg": _number(minimum=0.0, exclusiveMaximum=90.0),
                },
                required=("target_position_m",),
            )
        ),
    ),
    _knob(
        SLOT_TABLE_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.LOGICAL_GRAPH,),
        _slot_table_schema(),
    ),
    _knob(
        NEXT_HOP_KNOB,
        KnobTargetLevel.NODE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.LOGICAL_GRAPH,),
        _NEXT_HOP_VALUE,
    ),
    _knob(
        JAMMER_ENABLED_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
        {"type": "boolean"},
    ),
    _knob(
        NODE_ENABLED_KNOB,
        KnobTargetLevel.NODE,
        ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT,
        (DirtyGraphKind.LOGICAL_GRAPH, DirtyGraphKind.INTERFERENCE_GRAPH),
        {
            "type": "boolean",
            "description": "false takes the node out of service at once, as an outage does: it"
            " stops emitting, routes no longer pass through it and it hears nothing. true brings"
            " it back.",
        },
    ),
    _knob(
        PRB_SCHEDULER_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.NONE,),
        {"enum": list(PRB_SCHEDULERS)},
    ),
)


def reference_capability_manifest(*, cpu_arch: CpuArch | None = None) -> EngineCapabilityManifest:
    """Return the ``Engine Capability Manifest`` of the reference engine build.

    ``cpu_arch`` defaults to the architecture of the host this code runs on, because the
    reference engine is pure Python/NumPy and executes wherever the runner starts it.
    """
    return EngineCapabilityManifest(
        engine_capability_api=ENGINE_CAPABILITY_API,
        ns3_baseline_id=NS3_BASELINE_ID,
        cpu_arch=cpu_arch if cpu_arch is not None else detect_cpu_arch(),
        supported_ir_versions={kind: SUPPORTED_IR_VERSION for kind in MaterializedIrKind},
        primitives=_PRIMITIVES,
        observables={name: dict(schema) for name, schema in sorted(OBSERVABLES.items())},
        knobs=_KNOBS,
    )


def detect_cpu_arch() -> CpuArch:
    """Map ``(sys.platform, platform.machine())`` to the frozen ``CpuArch`` enumeration."""
    import platform
    import sys

    machine = platform.machine().lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}.get(
        machine
    )
    if arch is None:
        raise ValueError(f"unsupported CPU architecture {platform.machine()!r}")
    if sys.platform == "darwin":
        return CpuArch.DARWIN_ARM64 if arch == "arm64" else CpuArch.DARWIN_X86_64
    if sys.platform.startswith("linux"):
        return CpuArch.LINUX_ARM64 if arch == "arm64" else CpuArch.LINUX_AMD64
    raise ValueError(f"unsupported platform {sys.platform!r} for architecture {machine!r}")
