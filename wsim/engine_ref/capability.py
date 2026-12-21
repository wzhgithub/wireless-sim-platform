"""``Engine Capability Manifest`` of the reference engine (ADR-0008).

:func:`reference_capability_manifest` is the single validation truth source for every
``ModelSpecRef`` a scenario may point at the reference engine adapter.
It declares the sixteen core ``Engine Primitive`` schemas, the observable state a
``Control Policy Plugin`` may read through ``SimViewSnapshot``, the writable ``Control Knob``
definitions (value schema, target level, ``apply_boundary``, ``dirty_graphs``) and the
``Materialized IR`` versions the four readers accept.

Conventions
-----------
* Every model-slot parameter is optional unless the primitive is meaningless without it, so
  the official Scenario Presets (which name primitives without ``params``) compile unchanged.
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

#: Capability API version exported by this engine build (SemVer).
ENGINE_CAPABILITY_API = "1.0.0"
#: Identity of the engine semantics the reference engine reproduces.
NS3_BASELINE_ID = "wsim-reference-python-1.0.0"
#: Version of the adapter implementation, mixed into ``engine_image_digest``.
ADAPTER_VERSION = "1.0.0"
#: ``ir_schema_version`` accepted by every reader.
SUPPORTED_IR_VERSION = "1.0"

# --- knob ids -----------------------------------------------------------------

CENTER_FREQ_KNOB = "radio.center_freq_hz"
TX_POWER_KNOB = "radio.tx_power_dbm"
MCS_KNOB = "radio.mcs"
POINTING_KNOB = "antenna.pointing_az_deg"
SLOT_TABLE_KNOB = "tdma.slot_table"
NEXT_HOP_KNOB = "routing.next_hop"
JAMMER_ENABLED_KNOB = "jammer.enabled"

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


_EMPTY_OBJECT = _object({})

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
            },
            required=("exponent",),
        ),
    ),
    PrimitiveSchema(
        primitive_id="prop.free_space.v1",
        category=PrimitiveCategory.CHANNEL,
        version="1.0.0",
        params_json_schema=_EMPTY_OBJECT,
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
)

#: Observables a control policy can read: numeric ones populate ``SimViewSnapshot.node_metrics``.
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
}

_NEXT_HOP_VALUE = _object(
    {
        "dst_node_id": {"type": "string", "minLength": 1},
        "next_hop_node_id": _nullable({"type": "string", "minLength": 1}),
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
