"""Scenario Compiler (Seam S1) — ``compile_scenario`` and its supporting public seams.

Public seams
------------
* :func:`compile_scenario` — ``ScenarioSpec`` + ``EngineCapabilityManifest`` → ``BuildPlan``.
* :func:`check_host_requirements` — a scenario that requires Sionna RT is refused on a host
  without it, before anything of it is materialized.
* :func:`expand_presets` — strict ID-keyed ``ScenarioPreset`` composition.
* :func:`expand_control_scope` — ``ControlScope`` → sorted canonical target ids.
* :func:`resolve_control_dag` — backbone + custom ``ControlStage`` topological order.
* :func:`load_preset_file` — load a YAML/JSON Scenario Preset bundle.

Conventions shared with the runtime bridge and the engine
---------------------------------------------------------
* Target ids: ``node:{node_id}``, ``iface:{node_id}:{interface_id}``, ``subnet:{subnet_id}``,
  ``global``. A scope expands to the *closure* of what it selects (a node covers its Radio
  Interfaces, a subnet covers its member nodes). Owner maps are keyed
  ``f"{target_id}::{knob_id}"`` and ``f"{target_id}::{topic}"``.
* A propagation model is *passthrough* (no synthetic path loss / fading) when its type id carries
  a passthrough token such as ``prop.passthrough.v1``; ``MEASURED_LOSS_TRACE`` requires one.
* A MAC primitive is transmit-only when its id says so (``mac.tx_only.v1``); every other MAC
  primitive is assumed to run a receiver and is rejected on ``JAMMER`` nodes.
* A MAC primitive is the one a station grants its uplink by when its id is ``mac.ul_grant.v1``;
  it is mounted at both ends of a link (a station and the terminals that wait for its grants) or
  at neither.
* A ``windowed_event`` trigger whose ``event_kind`` names a raw per-packet callback
  (``on_packet_rx``, ``per_packet``, ...) is rejected regardless of its cooldown.
* A preset's ``default_analyzers`` join ``BuildPlan.expanded_scenario.plugin_bindings``; the
  runtime must schedule only instances whose locked plugin kind is ``CONTROL_POLICY``.
* ``control_dag`` always lists the four backbone stages, as empty slots when nothing is bound
  to them, followed by every custom stage some bound plugin declares.
* A scenario names a ``Constellation`` by ``constellation_ref`` (``constellation_id@version``); the
  compiler resolves it — from the ``constellations`` given to it, then from the four the platform
  ships — and writes the document on ``BuildPlan.constellation``. A ``Satellite Node`` mounts
  ``mob.orbit.v1`` and claims one satellite of that constellation by an ``orbit``; it has no
  ``position_m`` of its own (ADR-0015).

Rules that fail closed
----------------------
* Every ``CONTROL_POLICY`` binding must declare an explicit ``TriggerPolicy``, its manifest must
  declare a ``ControlStage`` placement, and its ``ControlScope`` must resolve to at least one
  target.
* A model slot names an engine primitive (exact ``type`` and ``version``) or a registered
  ``MATERIALIZED_MODEL`` plugin. Materializing either kind of reference needs an injected
  ``Materializer`` *and* an implementation in ``materialized_plugins``.
* A Materialized Plugin invocation receives, as ``upstream_assets`` (keyed by ``asset_id``),
  exactly the bound assets its params name.
* A scenario that sets ``requires_sionna_rt`` is refused, with ``CapabilityMismatchError``, on a
  host without Sionna RT — before anything of it is materialized, so that nothing falls back to
  the built-in ray caster. The host is asked through the Sionna RT adapter's own probe unless the
  caller says whether it has Sionna RT.
* An injected lookup mapping is authoritative; the ``ArtifactStore`` is consulted only for
  mappings that were omitted. Assets fetched from the store have their content digest
  re-verified.
* A plugin binding names its plugin by a version (``1.1.0``) or by a range (``^1.0.0``,
  ``>=1.0.0,<2.0.0``). A range resolves to the newest version the ``plugins`` mapping offers inside
  it, and the plan carries that version; a version the mapping does not offer is unresolved, even
  where the store still holds it from an earlier build. ``RunExecutor.compile`` passes the host's
  ``PluginCatalog`` as that mapping.
* ``build_plan_digest`` (see :func:`build_plan_digest_payload`) covers every field of the plan
  except a Materialized IR's ``uri`` and ``cache_hit``, so cache hits never change it.
"""

from wsim.compiler._naming import (
    ORBIT_MOBILITY,
    STATION_GRANTED_UPLINK_MAC,
    is_orbit_mobility,
    is_passthrough_propagation_model,
    is_raw_per_packet_trigger,
    is_rx_capable_mac,
    is_station_granted_uplink_mac,
)
from wsim.compiler._target_ids import (
    GLOBAL_TARGET_ID,
    interface_target_id,
    node_target_id,
    subnet_target_id,
    target_level_of,
)
from wsim.compiler.capability import EngineCapability, validate_against_schema
from wsim.compiler.constellations import resolve_constellation
from wsim.compiler.control_dag import DEFAULT_CONTROL_BACKBONE, resolve_control_dag
from wsim.compiler.control_scope import (
    blackboard_owner_key,
    expand_control_scope,
    knob_owner_key,
)
from wsim.compiler.facade import build_plan_digest_payload, compile_scenario
from wsim.compiler.presets import expand_presets, load_preset_file
from wsim.compiler.requirements import check_host_requirements

__all__ = [
    "DEFAULT_CONTROL_BACKBONE",
    "EngineCapability",
    "GLOBAL_TARGET_ID",
    "ORBIT_MOBILITY",
    "STATION_GRANTED_UPLINK_MAC",
    "blackboard_owner_key",
    "build_plan_digest_payload",
    "check_host_requirements",
    "compile_scenario",
    "expand_control_scope",
    "expand_presets",
    "interface_target_id",
    "is_orbit_mobility",
    "is_passthrough_propagation_model",
    "is_raw_per_packet_trigger",
    "is_rx_capable_mac",
    "is_station_granted_uplink_mac",
    "knob_owner_key",
    "load_preset_file",
    "node_target_id",
    "resolve_constellation",
    "resolve_control_dag",
    "subnet_target_id",
    "target_level_of",
    "validate_against_schema",
]
