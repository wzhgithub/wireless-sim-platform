"""The second validation experiment of the satellite line (ADR-0015, "Three milestones and four
experiments"; Q35): the park's terminals under the first shell of Starlink, in two cases set side
by side.

This module writes the two scenario documents of the experiment beside itself, from the park's own
builder (``presets_examples.venues.campus_binjiang``: its 200 terminals, where the page starts each
of them, how each of them moves and what each of them sends), of which each case keeps one in
:data:`KEEP_ONE_TERMINAL_IN` of each kind, for the budget's sake. Write them again from the
repository root:

    uv run python -m scenarios_examples.leo_park.build

The two cases differ in one thing: how the terminals reach the network, and the traffic of every
terminal ends at the park's core gateway in both.

* ``leo_park_by_satellite.yaml`` is the main case. The park's five stations are taken out, and
  with them the park's own policy of handover between stations (``plugins_examples.handover_a3``),
  which has no station left to hand a terminal over to. Every terminal reaches the network by
  satellite alone: a `Service Link` to each satellite whose beams pass over the park in the run,
  the handover between satellites bound over every terminal, and its traffic carried on over the
  satellite's `Transparent Payload` to the park's one `Feeder Station`, which hands it on to the
  core over a backhaul like a station's. The terminal is the VSAT of the first experiment
  (``leo_single_pass.yaml``), for a terminal that speaks to a satellite speaks in its band.
* ``leo_park_by_stations.yaml`` is the control. The park as it ships: its five stations grant its
  uplink (``mac.ul_grant.v1``), its terminals walk and drive on their routes and the park's policy
  hands them from station to station, and each station hands what it receives to the core over its
  backhaul. The satellites and the `Feeder Station` are declared as well, under the same
  constellation and the same channel, so that the run takes the engine's satellite path — every
  link carries its delay of propagation — and the two cases differ in the access alone. No terminal
  is linked to a satellite there, so the handover between satellites is bound nowhere in the
  control: it would have nothing to decide.

The park as it ships, and what is changed in it:

* Nothing is held still. Every pedestrian and every vehicle keeps the ``Node Profile`` the park
  gives it — ``mob.waypoints.v1`` over a closed loop whose corners are offsets from where the page
  starts it — so it goes round its loop and comes back to where it began, for as long as the run
  lasts; its position is a closed form of the virtual time, never integrated, so nothing drifts
  over the 2,260 s. A pedestrian's loop takes 279 to 1,105 s and a vehicle's 115 to 345 s, so each
  goes round at least twice. The builder changes the run's ``duration_s`` and each flow's
  ``stop_s``, and nothing else in a terminal.
* The traffic is the park's within capacity (Q37): a pedestrian offers two packets a second, a
  vehicle six and a camera eight, 64 bytes each in the most robust modulation, from the start of
  the run to its end.
* The core gateway stays in both cases, so that the traffic of every terminal ends at the same
  node. In the main case the stations' backhauls are gone with the stations, so the `Feeder
  Station` is given one of its own — the park's backhaul radio of a station, its dish pointed from
  where the Feeder Station stands at the core — and a `Backbone Link` to the core's first
  interface. There a packet's path is terminal, satellite, Feeder Station, core; in the control it
  is terminal, station, core.
* The park's granted uplink stays in the control and cannot in the main case: a terminal that
  mounts ``mac.ul_grant.v1`` transmits only with a grant, and the Scenario Compiler refuses a link
  from it to anything but a station that grants; a satellite is no station. Nor does the VSAT take
  blocks from the beam that holds it (``mac.prb_ofdma.v1``): a terminal in no beam would then keep
  everything it is offered for the minutes until a beam holds it, and the run would deliver, in
  two passages of seconds, the packets of the twenty-three minutes before them. The VSAT sends in
  a transmit slot of its own instead, as the first experiment's terminal does, and a packet offered
  while no beam holds its terminal is refused before the air with ``LINK_OUTAGE`` and lost.

What is assumed, and used (Q50; the conventions of the record's fourth and fifth rounds):

* the park stands at 30 degrees north and 120 degrees east, said in ``ground_origin`` — the
  assumed place of the park, where the constellation's one `Feeder Station` stands too;
* the constellation is the first generation of Starlink as authorised (``starlink-gen1@1.0.0``),
  and the experiment is under its first orbital shell (``shell-550-53``: 550 km, 53 degrees,
  1,584 satellites);
* the channel is that of TR 38.811 (``prop.ntn_38_811.v1``) in a suburban environment with the
  scintillations switched on, as in the first experiment; a link between two nodes on the ground
  keeps the park's log-distance model, of exponent 3.

The run is 2,260 s. With the phases the preset gives its shell at the start of the simulation, the
beams of two satellites of the shell pass over the park in that time — plane 20, satellite 19 from
1,396.7 s, the satellite of the first experiment, and plane 67, satellite 0 from 2,248.6 s — and no
other: the pattern of the nineteen beams in Ku band is some 34 km across and crosses the park at
7 km a second, so a satellite holds a terminal in its beams for a few seconds of a pass; the
park's terminals stand within a kilometre of one another, so a passage holds them all within a
second of one another. The run is as long as it is so that a terminal lives through the passage
from the first satellite to the second: one `Satellite Handover`. The other 1,582 satellites of the
shell are not declared in the documents. None of them brings its beams over the park in the run, so
no terminal could be handed to one, while the engine would observe each of them from each terminal
at every refresh of the coupling while it stood above the park's horizon (the rule of
``wsim/engine_ref/satellites.py``), which is the cost that rule was written to keep down.

Budget (Round 5): ``BUDGET_WALL_S`` and ``BUDGET_MEMORY_GB`` below, set from probes before the
first full run; ``scenarios_examples/README.md`` says what was measured.

Run a case from the repository root (the store is where runs are archived):

    uv run wsim run scenarios_examples/leo_park/leo_park_by_satellite.yaml \
        --store-root <a directory outside the repo>
    uv run wsim run scenarios_examples/leo_park/leo_park_by_stations.yaml \
        --store-root <a directory outside the repo>

Field reference: schemas/scenario_spec.schema.json
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

from presets_examples.venues import campus_binjiang as park
from wsim.contracts import (
    ControlScope,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    RadioInterfaceSpec,
    ScenarioSpec,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.models import GroundOrigin

HERE = Path(__file__).resolve().parent

#: The two documents, named so that they read as one family with ``leo_single_pass.yaml``.
SATELLITE_ONLY_DOCUMENT = "leo_park_by_satellite.yaml"
STATIONS_ON_DOCUMENT = "leo_park_by_stations.yaml"

SATELLITE_ONLY_ID = "leo-park-by-satellite"
STATIONS_ON_ID = "leo-park-by-stations"

CONSTELLATION_REF = "starlink-gen1@1.0.0"
#: The first orbital shell of the preset: 550 km, 53 degrees, 72 planes of 22 satellites.
SHELL_ID = "shell-550-53"

#: The satellites of the shell whose beams pass over the park during the run, by node id, with the
#: plane and the place in it of the satellite each claims. They are named in the order in which
#: they pass, which is also the order of their ids: the engine takes a terminal linked to several
#: satellites to be served by the one whose id sorts first until a handover names another, and the
#: policy can hand a terminal over only to a satellite it is linked to.
SATELLITES: tuple[tuple[str, int, int], ...] = (("sat-1", 20, 19), ("sat-2", 67, 0))

#: How long the run is: from the start of the simulation past the second passage, at about 2,249 s.
DURATION_S = 2260.0

#: The budget of a run of either case, set before the first full run (Round 5): ``BUDGET_WALL_S``
#: of wall time and ``BUDGET_MEMORY_GB`` of memory at the most, on the machine the README names.
#: It is the budget the experiment was first given — twenty times the first experiment's time and
#: eight times its memory — and it stands: the rebuilt park costs more per terminal, and each case
#: keeps fewer terminals rather than running for less time or under a larger budget. The engine
#: traces each terminal's view of each satellite it is linked to at every refresh of the coupling,
#: ten times a second, so the cost grows with the product of the two; and the park's traffic within
#: capacity is twice what it was first given, each packet offered without service leaving four
#: records of refused attempts. Probes of 20 to 1,500 s gave the cost of a second of the run for 25
#: and 22 terminals (``scenarios_examples/README.md``): with 25 the main case would end at about
#: 7.6 GB, within 8 GB by less than a twentieth, so the sample was cut to 22.
BUDGET_WALL_S = 1200.0
BUDGET_MEMORY_GB = 8.0

#: How many of the park's terminals each case keeps: one in ``KEEP_ONE_TERMINAL_IN`` of each kind,
#: in the park's order — 15 of its 144 pedestrians, 4 of its 32 vehicles and 3 of its 24 cameras,
#: 22 of its 200. With all of them the main case would take about 70 minutes and some 60 GB, over
#: the budget several times; with these it keeps within it, and the measures are the park's still,
#: for its terminals move within a kilometre of one another and see the same sky, and what differs
#: among them is the traffic of their kind and the stations they pass, which the share keeps.
KEEP_ONE_TERMINAL_IN = 10

#: Where the origin of the park's positions stands on Earth: the assumed place of the park (Q50),
#: where the constellation's one Feeder Station stands.
GROUND_ORIGIN = GroundOrigin(latitude_deg=30.0, longitude_deg=120.0)

#: The Feeder Station: the park's gateway to the satellites, the first experiment's, at the park's
#: centre.
FEEDER_STATION_ID = "gw"
FEEDER_STATION_PROFILE_ID = "feeder-station"
FEEDER_STATION_POSITION_M = (0.0, 0.0, 20.0)

#: The channel of TR 38.811, as the first experiment's, over the park's own model for a link on the
#: ground: its exponent is read from the park's scenario, so the control's stations serve their
#: terminals under the loss they were shipped with.
NTN_ENVIRONMENT = "suburban"
NTN_SCINTILLATION = True

#: The handover between satellites, bound over every terminal of the main case and polled every
#: ``DECISION_MS``, at the defaults of the policy (``plugins_examples.handover_satellite``): the
#: numbers are to be found by experiment, as the owner said, and this is the first.
HANDOVER_PLUGIN_ID = "plugins_examples.handover_satellite"
HANDOVER_PLUGIN_VERSION = "1.0.0"
HANDOVER_INSTANCE_ID = "satellite-handover"
DECISION_MS = 100.0

#: The frame the VSAT sends in: the first experiment's slot of ``VSAT_SLOT_S``, with a slot to each
#: of up to ``VSAT_SLOTS_PER_FRAME`` terminals. The engine gives every terminal that lets it a slot
#: of its own, so no two of the park's transmit together; a packet waits for its terminal's slot
#: at most one frame, 50 ms, where the park's own terminal waits at most one slot of 5 ms for a
#: grant.
VSAT_SLOT_S = 0.001
VSAT_SLOTS_PER_FRAME = 50


# -- the radios of the satellite path: those of the first experiment ----------------------


@functools.lru_cache(maxsize=1)
def _first_experiment() -> dict[str, Any]:
    """The scenario document of the first experiment, as plain JSON data, for the radios it gives
    the satellite, the Feeder Station and the terminal."""
    document = yaml.safe_load((HERE.parent / "leo_single_pass.yaml").read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    plain: dict[str, Any] = json.loads(json.dumps(document))
    return plain


def _interface_of(profile: Mapping[str, Any], interface_id: str) -> dict[str, Any]:
    return next(item for item in profile["interfaces"] if item["interface_id"] == interface_id)


def satellite_profile() -> NodeProfile:
    """The ``Satellite Node``: a `Service Link` interface in Ku band and a `Feeder Link` interface
    in Ka band, on an orbit, transmitting in no slot of its own, for a `Transparent Payload`
    forwards without going on the air as a node of its own."""
    return NodeProfile.model_validate(_first_experiment()["node_profiles"]["satellite"])


def _backhaul_to_the_core() -> RadioInterfaceSpec:
    """A backhaul like a station's, from where the Feeder Station stands at the core: the park's own
    Radio Interface of a station's backhaul — its channel, its slot and its dish — with the dish
    pointed from the Feeder Station instead of from the station."""
    station = park.binjiang_profiles()[park.station_profile_id(0)]
    access, backhaul = station.interfaces
    assert access.interface_id == "rf0" and backhaul.interface_id == "rf1"
    plain: dict[str, Any] = json.loads(backhaul.model_dump_json())
    # The park's own rule for a dish pointed from a station at the core.
    plain["antenna"]["params"].update(
        park._dish_towards(FEEDER_STATION_POSITION_M, park.core_position())
    )
    return RadioInterfaceSpec.model_validate(plain)


def feeder_station_profile(to_the_core: bool = False) -> NodeProfile:
    """The `Feeder Station`: the first experiment's gateway, which hears the feeder link on a dish
    of 45 dBi pointed at the zenith, under a profile id of its own. With ``to_the_core`` it mounts
    a backhaul to the park's core as well, as a station does."""
    gateway = dict(_first_experiment()["node_profiles"]["gateway"])
    gateway["profile_id"] = FEEDER_STATION_PROFILE_ID
    if to_the_core:
        gateway["interfaces"] = [
            *gateway["interfaces"],
            json.loads(_backhaul_to_the_core().model_dump_json()),
        ]
    return NodeProfile.model_validate(gateway)


def satellite_vsat() -> RadioInterfaceSpec:
    """The access radio of a terminal served by satellite: the VSAT of the first experiment — a
    60 cm antenna of about 35 dBi pointed at the zenith, 33 dBm over 250 MHz in Ku band — sending
    in a transmit slot of its own, which the engine assigns to each interface."""
    radio = dict(_interface_of(_first_experiment()["node_profiles"]["terminal"], "rf0"))
    stack = dict(radio["protocol_stack"])
    stack["params"] = {
        "frame_duration_s": VSAT_SLOT_S * VSAT_SLOTS_PER_FRAME,
        "slots_per_frame": VSAT_SLOTS_PER_FRAME,
    }
    radio["protocol_stack"] = stack
    return RadioInterfaceSpec.model_validate(radio)


def satellite_node(node_id: str, plane_index: int, satellite_index: int) -> HeterogeneousNodeSpec:
    """A ``Satellite Node`` claiming one satellite of the shell by its plane and its place in it."""
    return HeterogeneousNodeSpec.model_validate(
        {
            "node_id": node_id,
            "profile_id": "satellite",
            "orbit": {
                "shell_id": SHELL_ID,
                "plane_index": plane_index,
                "satellite_index": satellite_index,
            },
        }
    )


def satellite_nodes() -> dict[str, HeterogeneousNodeSpec]:
    """The ``Satellite Node`` s of the experiment, by node id."""
    return {
        satellite: satellite_node(satellite, plane_index, satellite_index)
        for satellite, plane_index, satellite_index in SATELLITES
    }


def feeder_station() -> HeterogeneousNodeSpec:
    """The Feeder Station at the park's centre."""
    return HeterogeneousNodeSpec.model_validate(
        {
            "node_id": FEEDER_STATION_ID,
            "profile_id": FEEDER_STATION_PROFILE_ID,
            "position_m": list(FEEDER_STATION_POSITION_M),
            "metadata": {"terminal_type": "feeder_station"},
        }
    )


def feeder_links() -> tuple[LogicalLinkSpec, ...]:
    """The `Feeder Link` by which each satellite hands a packet on to the station."""
    return tuple(
        LogicalLinkSpec(
            link_id=f"{satellite}>{FEEDER_STATION_ID}",
            src_node_id=satellite,
            src_interface_id="feeder",
            dst_node_id=FEEDER_STATION_ID,
            dst_interface_id="rf0",
            link_role=LinkRole.FEEDER,
        )
        for satellite, _plane, _satellite in SATELLITES
    )


def feeder_backhaul() -> LogicalLinkSpec:
    """The `Backbone Link` by which the Feeder Station hands a packet on to the park's core, over
    the channel of the first station's backhaul, which no station uses in the main case."""
    return LogicalLinkSpec(
        link_id=f"{FEEDER_STATION_ID}>{park.CORE_ID}",
        src_node_id=FEEDER_STATION_ID,
        src_interface_id="rf1",
        dst_node_id=park.CORE_ID,
        dst_interface_id="rf0",
        link_role=LinkRole.BACKBONE,
    )


def service_links(terminals: Iterable[HeterogeneousNodeSpec]) -> dict[str, LogicalLinkSpec]:
    """The `Service Link` from every terminal to every satellite that passes over the park, named
    so that a terminal's links sort as its satellites do."""
    return {
        f"{terminal.node_id}>{satellite}": LogicalLinkSpec(
            link_id=f"{terminal.node_id}>{satellite}",
            src_node_id=terminal.node_id,
            src_interface_id="rf0",
            dst_node_id=satellite,
            dst_interface_id="service",
            link_role=LinkRole.SERVICE,
        )
        for terminal in terminals
        for satellite, _plane, _satellite in SATELLITES
    }


def handover_binding() -> PluginBinding:
    """The policy of handover between satellites over every terminal, polled every
    ``DECISION_MS``."""
    return PluginBinding(
        instance_id=HANDOVER_INSTANCE_ID,
        plugin_id=HANDOVER_PLUGIN_ID,
        plugin_version=HANDOVER_PLUGIN_VERSION,
        scope=ControlScope(roles=(NodeRole.TERMINAL,)),
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=DECISION_MS),
    )


def ntn_propagation() -> ModelSpecRef:
    """The channel of the scenario: that of TR 38.811 for the satellite links, and the park's own
    log-distance model for a link between two nodes on the ground."""
    exponent = park.build_campus_binjiang_scenario().environment.propagation.params["exponent"]
    return ModelSpecRef(
        type="prop.ntn_38_811.v1",
        version="1.0.0",
        params={
            "environment": NTN_ENVIRONMENT,
            "scintillation": NTN_SCINTILLATION,
            "terrestrial_exponent": exponent,
        },
    )


# -- the two cases -----------------------------------------------------------------------


def _kept_terminals(of: ScenarioSpec) -> frozenset[str]:
    """The ids of the terminals the experiment keeps: every ``KEEP_ONE_TERMINAL_IN``-th of each
    kind, counted from the first, in the order the park ships them."""
    kept: set[str] = set()
    for kind in ("ped", "veh", "cam"):
        of_kind = sorted(
            node_id for node_id, node in of.nodes.items() if node_id.startswith(f"{kind}-")
        )
        kept.update(of_kind[::KEEP_ONE_TERMINAL_IN])
    return frozenset(kept)


def _only_kept(of: ScenarioSpec, kept: frozenset[str]) -> dict[str, Any]:
    """The sections of ``of`` that name only the terminals in ``kept`` among its terminals — its
    nodes, the ``Node Profile`` s they mount, its links and its flows — to update a copy of it
    with; its stations and its core stay as they are. The park gives every pedestrian and every
    vehicle a ``Node Profile`` of its own, so a terminal's profile goes when the terminal does."""

    def is_kept(node_id: str) -> bool:
        return not node_id.startswith(("ped-", "veh-", "cam-")) or node_id in kept

    nodes = {node_id: node for node_id, node in of.nodes.items() if is_kept(node_id)}
    return {
        "nodes": nodes,
        "node_profiles": {
            profile_id: of.node_profiles[profile_id]
            for profile_id in sorted({node.profile_id for node in nodes.values()})
        },
        "logical_links": {
            link_id: link
            for link_id, link in of.logical_links.items()
            if is_kept(link.src_node_id) and is_kept(link.dst_node_id)
        },
        "traffic_flows": {
            flow_id: flow
            for flow_id, flow in of.traffic_flows.items()
            if is_kept(flow.src_node_id) and is_kept(flow.dst_node_id)
        },
    }


def _terminals(of: ScenarioSpec) -> tuple[HeterogeneousNodeSpec, ...]:
    """The terminals among the nodes of ``of``: every node whose ``Node Profile`` is a terminal's,
    which leaves out the stations and the core."""
    return tuple(
        node
        for node in of.nodes.values()
        if of.node_profiles[node.profile_id].role is NodeRole.TERMINAL
    )


def sky_nodes() -> dict[str, HeterogeneousNodeSpec]:
    """The nodes of the sky and of its ground segment: the Feeder Station and the satellites."""
    station = feeder_station()
    return {station.node_id: station, **satellite_nodes()}


def _park() -> ScenarioSpec:
    """The park as it ships, with one change made alike in both cases: it keeps one terminal in
    :data:`KEEP_ONE_TERMINAL_IN` of each kind, in the park's own order, for the reason given there,
    and its traffic runs to the end of the experiment's run.

    Nothing else in it is changed. Its pedestrians and vehicles keep the ``Node Profile`` the park
    gives each of them, ``mob.waypoints.v1`` over a closed loop, and go round their loops for as
    long as the run lasts: the park's run is sixty seconds and this one is 2,260, and a terminal's
    position is a closed form of the virtual time, so it is on its loop at the end of the run as at
    the start. Its five stations, its core, its links and the park's binding of its handover policy
    stay as they are; the main case takes the stations out again and the control keeps them.
    """
    shipped = park.build_campus_binjiang_scenario()
    thinned = shipped.model_copy(update=_only_kept(shipped, _kept_terminals(shipped)))
    return thinned.model_copy(
        update={"traffic_flows": _over_the_run(thinned.traffic_flows.values())}
    )


def _core(of: ScenarioSpec) -> tuple[str, NodeProfile, HeterogeneousNodeSpec]:
    """The park's core gateway: the id of its ``Node Profile``, the profile and the node, as the
    park ships them."""
    core = of.nodes[park.CORE_ID]
    return core.profile_id, of.node_profiles[core.profile_id], core


def _over_the_run(flows: Iterable[TrafficFlowSpec]) -> dict[str, TrafficFlowSpec]:
    """The park's flows, each sending from the start of the run to its end."""
    return {flow.flow_id: flow.model_copy(update={"stop_s": DURATION_S}) for flow in flows}


def _sky_profiles(feeder_to_the_core: bool) -> dict[str, NodeProfile]:
    return {
        "satellite": satellite_profile(),
        FEEDER_STATION_PROFILE_ID: feeder_station_profile(feeder_to_the_core),
    }


def satellite_only_case() -> ScenarioSpec:
    """The main case: the park without its stations, every terminal reaching the network by
    satellite alone under the handover between satellites, and the core where its traffic ends."""
    park_scenario = _park()
    terminals = _terminals(park_scenario)
    core_profile_id, core_profile, core = _core(park_scenario)
    profiles = {
        profile_id: profile.model_copy(update={"interfaces": (satellite_vsat(),)})
        for profile_id, profile in park_scenario.node_profiles.items()
        if profile.role is NodeRole.TERMINAL
    }
    return ScenarioSpec(
        scenario_id=SATELLITE_ONLY_ID,
        duration_s=DURATION_S,
        environment=EnvironmentSpec(propagation=ntn_propagation()),
        constellation_ref=CONSTELLATION_REF,
        ground_origin=GROUND_ORIGIN,
        node_profiles={
            **_sky_profiles(feeder_to_the_core=True),
            core_profile_id: core_profile,
            **profiles,
        },
        nodes={**sky_nodes(), core.node_id: core, **{t.node_id: t for t in terminals}},
        logical_links={
            **service_links(terminals),
            **{link.link_id: link for link in feeder_links()},
            feeder_backhaul().link_id: feeder_backhaul(),
        },
        traffic_flows=_over_the_run(park_scenario.traffic_flows.values()),
        plugin_bindings={HANDOVER_INSTANCE_ID: handover_binding()},
        interference_pruning=park_scenario.interference_pruning,
        base_seed=park_scenario.base_seed,
        load_level=park_scenario.load_level,
    )


def stations_case() -> ScenarioSpec:
    """The control: the park as it ships, its stations granting its uplink and handing its terminals
    on to the core, under the same sky."""
    park_scenario = _park()
    return park_scenario.model_copy(
        update={
            "scenario_id": STATIONS_ON_ID,
            "version": "1.0.0",
            "duration_s": DURATION_S,
            "environment": EnvironmentSpec(propagation=ntn_propagation()),
            "constellation_ref": CONSTELLATION_REF,
            "ground_origin": GROUND_ORIGIN,
            "node_profiles": {
                **park_scenario.node_profiles,
                **_sky_profiles(feeder_to_the_core=False),
            },
            "nodes": {**park_scenario.nodes, **sky_nodes()},
            "logical_links": {
                **park_scenario.logical_links,
                **{link.link_id: link for link in feeder_links()},
            },
        }
    )


#: The two cases: the name of a case's document and what builds it.
CASES: tuple[tuple[str, Callable[[], ScenarioSpec]], ...] = (
    (SATELLITE_ONLY_DOCUMENT, satellite_only_case),
    (STATIONS_ON_DOCUMENT, stations_case),
)


# -- the documents -----------------------------------------------------------------------

_HEADER = """\
# The second validation experiment of the satellite line (ADR-0015; Q35): the park's terminals
# under the first shell of Starlink.
#
{what}
#
# This document is written by scenarios_examples/leo_park/build.py from the park's own builder.
# Write it again from the repository root, and change it there and not here:
#   uv run python -m scenarios_examples.leo_park.build
#
# What is assumed, and the budget, are set out in that module and in scenarios_examples/README.md.
#
# Run it from the repository root (the store is where runs are archived):
#   uv run wsim run scenarios_examples/leo_park/{name} --store-root <a directory outside the repo>
#
# Field reference: schemas/scenario_spec.schema.json
"""

_WHAT = {
    SATELLITE_ONLY_ID: (
        "# The main case: the park's five stations are taken out, and every terminal reaches the\n"
        "# network by satellite alone -- a Service Link to each satellite whose beams pass over\n"
        "# the park in the run, the handover between satellites bound over every terminal, and\n"
        "# its traffic carried on over the satellite to the park's Feeder Station and by it on to\n"
        "# the park's core gateway, where the traffic of every terminal ends."
    ),
    STATIONS_ON_ID: (
        "# The control: the park as it ships. Its five stations grant its uplink and hand on\n"
        "# receive on to the core gateway; its terminals walk and drive on their routes and are\n"
        "# handed from station to station by the park's policy. The satellites and the Feeder\n"
        "# Station are declared as well, under the same constellation and the same channel; no\n"
        "# terminal is linked to a satellite."
    ),
}


def document_name(scenario_id: str) -> str:
    """The name of the document of the case whose ``scenario_id`` this is."""
    return {SATELLITE_ONLY_ID: SATELLITE_ONLY_DOCUMENT, STATIONS_ON_ID: STATIONS_ON_DOCUMENT}[
        scenario_id
    ]


def document_text(spec: ScenarioSpec) -> str:
    """A case as the document shipped beside this module: a header, then the scenario in YAML with
    its keys in the order of its contract."""
    body = yaml.safe_dump(
        spec.model_dump(mode="json"),
        sort_keys=False,
        allow_unicode=True,
        width=1000,
        default_flow_style=None,
    )
    header = _HEADER.format(what=_WHAT[spec.scenario_id], name=document_name(spec.scenario_id))
    return header + body


def write_documents(directory: Path = HERE) -> tuple[Path, ...]:
    """Write both documents into ``directory`` and return their paths, in the order of
    :data:`CASES`."""
    written = []
    for name, case in CASES:
        path = directory / name
        path.write_text(document_text(case()), encoding="utf-8")
        written.append(path)
    return tuple(written)


if __name__ == "__main__":
    for written in write_documents():
        print(written)
