"""The fourth validation experiment of the satellite line (ADR-0015, "Three milestones and four
experiments"; Q28, Q29, Q44, Q45; the convention of the record's fifth round): the park's
terminals served by satellite alone, over the two payloads.

This module writes the four scenario documents of the experiment beside itself, from the second
experiment's main case (``scenarios_examples.leo_park.build``: the park without its stations, every
terminal reaching the network by satellite alone under the policy of handover, its traffic carried
to the park's one ``Feeder Station`` and by it on to the park's core gateway). Write them again from
the repository root:

    uv run python -m scenarios_examples.leo_regen.build

The park is the one the appearance line rebuilt: the terminals the second experiment keeps — 22 of
its 200, one in ten of each kind — walk and drive on their routes under the ``Node Profile`` the
park gives each, with its traffic and its run of 2,260 s, and the builder changes none of that; it
takes the second experiment's case and uses its pieces — its Feeder Station with the backhaul to the
core, its satellite node, its satellite's radios — rather than a second copy of them.

The four cases are the second experiment's main case with two things changed, each in two ways, so
that the comparison is fair in both directions:

* **The payload.** Over the ``Transparent Payload`` the satellite serving the park only amplifies
  and forwards: a terminal's packet is judged once, at the station, and only while the satellite
  has the station in its sight *and a ``Feeder Link`` declared down to it*. Over the
  ``Regenerative Payload`` the satellite carries the ``Base Station``: the packet is judged at the
  satellite and again on each leg beyond it — down its ``Feeder Link``, or over the ``Inter-
  Satellite Link`` s by the rule of the constellation when it has no link of its own down.
* **Which satellites the station is fed by.** A ``Feeder Station`` has a few antennas and serves
  the satellites it tracks. In the *direct* cases the station is fed from the two satellites whose
  beams pass over the park — the second experiment as it stands. In the *relay* cases it is fed
  from one satellite three planes away in each passage, which stands low in the west while the
  park's satellite is overhead; the satellites serving the park have no ``Feeder Link`` of their
  own, and a packet can reach the station only over three ``Inter-Satellite Link`` s. The sky of the
  second passage is the first passage's mirrored in the planes, so the second chain is the first's
  counterpart: from ``sat-2`` (plane 67) over planes 66 and 65 to plane 64, as the first goes from
  ``sat-1`` (plane 20) over planes 19 and 18 to plane 17.

So the table of the experiment is two by two: in the direct cases both payloads carry the park's
traffic in the passages, and the regenerative one shows what judging twice costs; in the relay
cases the transparent satellite carries nothing — it must go straight down and has no link down —
and the regenerative one carries the traffic over the grid, in both passages. The fourth experiment
as it was first written declared the first chain alone, and its relay cases lost the second passage
for a reason the case did not mean; both chains are declared now. What the comparison says is the
owner's to read; nothing in the model was changed to produce it.

What is assumed, and used, beyond the second experiment's assumptions:

* the links between satellites are those of the shipped preset ``starlink-gen1-regenerative@1.0.0``
  — the grid the owner chose (Q44), radio links in Ka band, within 5,000 km, between antennas of
  40 dBi — and the scenario gives their radios the frequency of 30 GHz, apart from the feeder
  downlink's 20 GHz;
* a ``Regenerative Payload`` hands a packet on over a radio of its own: the satellites of the
  regenerative cases carry a feeder dish of 40 dBi, 60 degrees wide, transmitting at 40 dBm — an
  assumption, for the feeder antenna of a regenerative satellite is not public — where a
  ``Transparent Payload`` radiates the transponder's output through the beams that serve the ground.
  The dish is pointed 45 degrees below the western horizon of the scenario's frame, as the cases
  were first written; the engine holds a node's pointing fixed in that frame, in orbit as on the
  ground, and does not turn it towards a node. The station therefore stands 45 degrees off the
  dish's axis while a satellite is over the park, and behind the dish while a satellite feeds the
  station from the west, where the pattern is at its floor of 20 dB below the peak;
* the station's dish in the relay cases is aimed at the satellites that feed it, where they stand
  during the passages: 13.4 degrees up, almost due west. In the direct cases it is aimed at the
  zenith, as the first and second experiments' is.

Budget (Round 5): the second experiment's, ``BUDGET_WALL_S`` and ``BUDGET_MEMORY_GB`` below, set
from probes before the first full run; ``README.md`` beside this module says what was measured.

Run a case from the repository root (the store is where runs are archived):

    uv run wsim run scenarios_examples/leo_regen/<document> \
        --store-root <a directory outside the repo>

Field reference: schemas/scenario_spec.schema.json
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from presets_examples.constellations import build_starlink_gen1_regenerative_constellation
from scenarios_examples.leo_park import build as park
from wsim.contracts import LinkRole, LogicalLinkSpec, NodeProfile, ScenarioSpec

HERE = Path(__file__).resolve().parent

#: The documents of the four cases: ``(payload, fed by)`` -> the name of the document.
DOCUMENTS: dict[tuple[str, str], str] = {
    ("transparent", "direct"): "transparent_direct.yaml",
    ("regenerative", "direct"): "regenerative_direct.yaml",
    ("transparent", "relay"): "transparent_relay.yaml",
    ("regenerative", "relay"): "regenerative_relay.yaml",
}

TRANSPARENT_REF = park.CONSTELLATION_REF
REGENERATIVE_REF = build_starlink_gen1_regenerative_constellation().ref

#: The satellites of the grid the cases declare, by node id with the plane and the place in it of
#: the satellite each claims: the two whose beams pass over the park in the run (the second
#: experiment's), and beside each of them the three satellites next to one another in the planes
#: that stand next to its own, towards the lower planes. The last of each three feeds the station
#: in the relay cases; the others are the way to it.
SATELLITES: tuple[tuple[str, int, int], ...] = (
    ("sat-1", 20, 19),
    ("sat-2", 67, 0),
    ("sat-3", 19, 19),
    ("sat-4", 18, 19),
    ("sat-5", 17, 19),
    ("sat-6", 66, 0),
    ("sat-7", 65, 0),
    ("sat-8", 64, 0),
)
#: Each satellite's place in its shell: its plane and its place in the plane, by node id.
ORBITS: dict[str, tuple[int, int]] = {
    satellite: (plane_index, satellite_index)
    for satellite, plane_index, satellite_index in SATELLITES
}

#: The chain of ``Inter-Satellite Link`` s from each satellite whose beams pass over the park to the
#: satellite that feeds the station in the relay cases: three hops, each across one plane towards
#: the lower planes. While a satellite is over the park, the satellite three planes below it stands
#: about 1,600 km west of the park, 13 degrees up, in the first passage and in the second alike.
CHAINS: dict[str, tuple[str, ...]] = {
    "sat-1": ("sat-1", "sat-3", "sat-4", "sat-5"),
    "sat-2": ("sat-2", "sat-6", "sat-7", "sat-8"),
}
#: The satellites that feed the station, by the cases' way of feeding it: the two over the park,
#: as the second experiment feeds it, or the last of each chain.
FED_BY: dict[str, tuple[str, ...]] = {
    "direct": ("sat-1", "sat-2"),
    "relay": ("sat-5", "sat-8"),
}

#: The budget of a run of any case, set before the first full run (Round 5): the second
#: experiment's, which this one shares in length and in the park it keeps.
BUDGET_WALL_S = park.BUDGET_WALL_S
BUDGET_MEMORY_GB = park.BUDGET_MEMORY_GB

#: The middle of each passage of the park's satellites, when the one that feeds the station in the
#: relay cases stands from the park as the two pairs of angles below say.
FIRST_PASSAGE_MID_S = 1398.5
SECOND_PASSAGE_MID_S = 2249.8

#: Where the satellite that feeds the station in the relay cases stands from the park during the
#: first passage, as the engine points an antenna: azimuth counted from east towards north, and
#: elevation. Read from the ephemerides at the middle of the passage by
#: ``feeder_satellite_direction`` below and held to it by a test. The station's dish is aimed there.
FEEDER_SATELLITE_AZIMUTH_DEG = 176.19
FEEDER_SATELLITE_ELEVATION_DEG = 13.42
#: Where the satellite that feeds the station in the second passage stands then: a third of a
#: degree from the aim, within the dish's width of it, so that the one dish serves both. Read and
#: held as the two above.
SECOND_FEEDER_SATELLITE_AZIMUTH_DEG = 176.54
SECOND_FEEDER_SATELLITE_ELEVATION_DEG = 13.31

#: The radio a ``Regenerative Payload`` carries on its ``Feeder Link``: a dish of 40 dBi, 60
#: degrees wide at half power, pointed 45 degrees below the western horizon of the scenario's frame
#: and transmitting at 40 dBm in Ka band over 100 MHz, free to send in every slot of a frame of ten.
#: An assumption (see the module's docstring).
REGENERATIVE_FEEDER_POWER_DBM = 40.0
REGENERATIVE_FEEDER_DISH = {
    "max_gain_db": 40.0,
    "beamwidth_3db_deg": 60.0,
    "pointing_az_deg": 180.0,
    "pointing_el_deg": -45.0,
}
#: The radio the same satellites carry on their ``Inter-Satellite Link`` s: 30 GHz — the uplink
#: half of Ka band, apart from the feeder downlink — over 100 MHz at 30 dBm; the antenna is the
#: one the constellation gives each end of a link.
ISL_FREQUENCY_HZ = 30e9
ISL_BANDWIDTH_HZ = 100e6
ISL_POWER_DBM = 30.0
SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}


# -- the sky of each case ----------------------------------------------------------------


def feeder_satellite_direction(satellite: str, at_s: float) -> tuple[float, float]:
    """Where ``satellite`` — one of those that feed the station in the relay cases, the last of a
    chain — stands from the park at ``at_s``, as the engine points an antenna: ``(azimuth from east
    towards north, elevation)``, in degrees, by the mathematics of orbits."""
    from wsim.engine_ref.orbits import link_geometry, satellite_state

    constellation = build_starlink_gen1_regenerative_constellation()
    shell = next(item for item in constellation.shells if item.shell_id == park.SHELL_ID)
    plane_index, satellite_index = ORBITS[satellite]
    geometry = link_geometry(
        satellite_state(shell, plane_index, satellite_index, at_s),
        park.GROUND_ORIGIN.latitude_deg,
        park.GROUND_ORIGIN.longitude_deg,
    )
    # The engine counts an azimuth from east towards north; the geometry from north, clockwise.
    return (90.0 - geometry.azimuth_deg) % 360.0, geometry.elevation_deg


def _interface_of(profile: dict[str, Any], interface_id: str) -> dict[str, Any]:
    return next(item for item in profile["interfaces"] if item["interface_id"] == interface_id)


def regenerative_satellite_profile() -> NodeProfile:
    """The ``Satellite Node`` of the regenerative cases: the second experiment's satellite, whose
    service radio a satellite speaks to terminals with — the first experiment's — with its feeder
    radio given the dish a ``Regenerative Payload`` hands a packet on with, and a third radio for
    its ``Inter-Satellite Link`` s; the last two are free to send in every slot of their frame, a
    link of 100 MHz being no bottleneck of the cases' traffic."""
    profile: dict[str, Any] = json.loads(park.satellite_profile().model_dump_json())
    service = _interface_of(profile, "service")
    feeder = _interface_of(profile, "feeder")
    feeder["antenna"] = {
        "type": "ant.directional.v1",
        "version": "1.0.0",
        "params": dict(REGENERATIVE_FEEDER_DISH),
    }
    feeder["tx_power_dbm"] = REGENERATIVE_FEEDER_POWER_DBM
    # The feeder radio may send in every slot of its frame: a link of 100 MHz is no bottleneck.
    feeder["protocol_stack"]["params"] = {**SLOT, "tx_slots": list(range(SLOT["slots_per_frame"]))}
    isl: dict[str, Any] = {
        "interface_id": "isl",
        "band_center_hz": ISL_FREQUENCY_HZ,
        "bandwidth_hz": ISL_BANDWIDTH_HZ,
        "tx_power_dbm": ISL_POWER_DBM,
        "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0", "params": {}},
        "protocol_stack": {
            "type": "mac.tdma.v1",
            "version": "1.0.0",
            "params": {**SLOT, "tx_slots": list(range(SLOT["slots_per_frame"]))},
        },
        "channel_mode": "physical_model",
    }
    profile["interfaces"] = [service, feeder, isl]
    return NodeProfile.model_validate(profile)


def station_profile(fed_from_afar: bool) -> NodeProfile:
    """The ``Feeder Station``: the second experiment's — the first experiment's gateway, whose dish
    of 45 dBi and 10 degrees hears a satellite over the park, with the backhaul by which it hands a
    packet on to the park's core. In the relay cases the same station with its dish aimed at the
    satellites that feed it, low in the west; its backhaul stands as the second experiment gives
    it."""
    station = park.feeder_station_profile(to_the_core=True)
    if not fed_from_afar:
        return station
    dish, *rest = station.interfaces
    assert dish.interface_id == "rf0"
    aimed = dish.model_copy(
        update={
            "antenna": dish.antenna.model_copy(
                update={
                    "params": {
                        **dish.antenna.params,
                        "pointing_az_deg": FEEDER_SATELLITE_AZIMUTH_DEG,
                        "pointing_el_deg": FEEDER_SATELLITE_ELEVATION_DEG,
                    }
                }
            )
        }
    )
    return station.model_copy(update={"interfaces": (aimed, *rest)})


def isl_links() -> dict[str, LogicalLinkSpec]:
    """The ``Inter-Satellite Link`` s of both chains, in both directions, by link id."""
    links: dict[str, LogicalLinkSpec] = {}
    for chain in CHAINS.values():
        for first, second in zip(chain, chain[1:], strict=False):
            for source, target in ((first, second), (second, first)):
                link_id = f"isl:{source}>{target}"
                links[link_id] = LogicalLinkSpec(
                    link_id=link_id,
                    src_node_id=source,
                    src_interface_id="isl",
                    dst_node_id=target,
                    dst_interface_id="isl",
                    link_role=LinkRole.INTER_SATELLITE,
                )
    return links


def feeder_links(fed_by: tuple[str, ...]) -> dict[str, LogicalLinkSpec]:
    """The ``Feeder Link`` from each satellite that feeds the station down to it, on the station's
    dish."""
    return {
        f"{satellite}>{park.FEEDER_STATION_ID}": LogicalLinkSpec(
            link_id=f"{satellite}>{park.FEEDER_STATION_ID}",
            src_node_id=satellite,
            src_interface_id="feeder",
            dst_node_id=park.FEEDER_STATION_ID,
            dst_interface_id="rf0",
            link_role=LinkRole.FEEDER,
        )
        for satellite in fed_by
    }


# -- the four cases ------------------------------------------------------------------------


def case(payload: str, fed_by: str) -> ScenarioSpec:
    """One of the four cases: ``payload`` is ``transparent`` or ``regenerative``, and ``fed_by``
    ``direct`` — the station is fed from the satellites over the park — or ``relay`` — from a
    satellite three planes away in each passage, over the ``Inter-Satellite Link`` s.

    Everything else is the second experiment's main case as it stands: its terminals and how they
    move, its traffic to the core, its policy of handover, its channel and its run."""
    if (payload, fed_by) not in DOCUMENTS:
        raise ValueError(f"no case {payload!r}, {fed_by!r}")
    base = park.satellite_only_case()
    relay = fed_by == "relay"
    regenerative = payload == "regenerative"
    profiles = dict(base.node_profiles)
    profiles[park.FEEDER_STATION_PROFILE_ID] = station_profile(relay)
    if regenerative:
        profiles["satellite"] = regenerative_satellite_profile()
    nodes = {key: node for key, node in base.nodes.items() if not node.orbit}
    nodes.update(
        {satellite: park.satellite_node(satellite, *ORBITS[satellite]) for satellite in ORBITS}
    )
    links = {
        key: link
        for key, link in base.logical_links.items()
        if link.link_role is not LinkRole.FEEDER
    }
    links.update(feeder_links(FED_BY[fed_by]))
    if regenerative:
        links.update(isl_links())
    return base.model_copy(
        update={
            "scenario_id": f"leo-park-{payload}-{fed_by}",
            "constellation_ref": REGENERATIVE_REF if regenerative else TRANSPARENT_REF,
            "node_profiles": profiles,
            "nodes": nodes,
            "logical_links": links,
        }
    )


_HEADER = """\
# The fourth validation experiment of the satellite line (ADR-0015; Q28, Q29, Q44, Q45): the
# park's terminals served by satellite alone, over the two payloads, with the station fed from
# the satellites over the park or from one three planes away over the Inter-Satellite Links.
#
# {what}
#
# This document is written by scenarios_examples/leo_regen/build.py from the second experiment's
# main case, on the park as it was rebuilt. Write it again from the repository root, and change it
# there and not here:
#   uv run python -m scenarios_examples.leo_regen.build
#
# What is assumed, and the budget, are set out in that module and in the README beside it.
#
# Run it from the repository root (the store is where runs are archived):
#   uv run wsim run scenarios_examples/leo_regen/{name} --store-root <a directory outside the repo>
#
# Field reference: schemas/scenario_spec.schema.json
"""

_WHAT = {
    ("transparent", "direct"): (
        "# The Transparent Payload, the station fed from the satellites over the park: the second\n"
        "# experiment's main case. A terminal's packet is judged once, at the station, and\n"
        "# carried only while the satellite serving it has the station in its beams."
    ),
    ("regenerative", "direct"): (
        "# The Regenerative Payload, the station fed from the satellites over the park: the\n"
        "# packet is judged at the satellite and again on its Feeder Link down to the station."
    ),
    ("transparent", "relay"): (
        "# The Transparent Payload, the station fed from a satellite three planes away in each\n"
        "# passage: the satellites over the park have no Feeder Link of their own and cannot go\n"
        "# straight down."
    ),
    ("regenerative", "relay"): (
        "# The Regenerative Payload with the Inter-Satellite Links, the station fed from a\n"
        "# satellite three planes away in each passage: the packet is judged at the satellite, on\n"
        "# each of three Inter-Satellite Links and on the Feeder Link down to the station."
    ),
}


def document_text(spec: ScenarioSpec) -> str:
    """A case as the document shipped beside this module: a header, then the scenario in YAML
    with its keys in the order of its contract."""
    body = yaml.safe_dump(
        spec.model_dump(mode="json"),
        sort_keys=False,
        allow_unicode=True,
        width=1000,
        default_flow_style=None,
    )
    payload = "regenerative" if spec.constellation_ref == REGENERATIVE_REF else "transparent"
    fed_by = "relay" if spec.scenario_id.endswith("-relay") else "direct"
    header = _HEADER.format(
        what=_WHAT[(payload, fed_by)].removeprefix("# "), name=DOCUMENTS[(payload, fed_by)]
    )
    return header + body


def write_documents(directory: Path = HERE) -> tuple[Path, ...]:
    """Write the four documents into ``directory`` and return their paths."""
    written = []
    for (payload, fed_by), name in DOCUMENTS.items():
        path = directory / name
        path.write_text(document_text(case(payload, fed_by)), encoding="utf-8")
        written.append(path)
    return tuple(written)


if __name__ == "__main__":
    for path in write_documents():
        print(path)
