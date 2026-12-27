"""The comparison of the model with the figures of 3GPP, in one place (Q49; ADR-0015, "What counts
as checked").

What counts as checked, by the owner's choice (Q49): at every elevation the reports tabulate, the
propagation delay of the model within 1 percent of the published value, and the round trips of the
transparent payload within 1 percent of those of TR 38.821; and the median of the coupling loss
within 2 dB of the cases of TR 38.821 Table 6.1.1.1-9, in S band and in Ka band. This module holds
that comparison whole, so that anyone can run it with one command and read, in what fails, exactly
the figure the model does not reproduce::

    uv run pytest tests/test_satellite/test_comparison_with_3gpp.py -q

The delay is taken from runs of the engine, not from its mathematics alone. For each orbit two
terminals, three gateways and one satellite are placed on the sphere where the reports put them: a
terminal at 10° and at 90° of elevation, a gateway at 5° (TR 38.811, clause 5.3) and at 10°
(TR 38.821, Tables 4.2-2 and 7.1-1). Beside each gateway stands a terminal at its place. One packet
is sent each way over the ``Transparent Payload`` on three paths, and the run's own output is read:
what each terminal on the ground traced of the satellite (``satellite_geometry``: its slant range
and the one-way delay of its link at the start of the run), and the ``signal_arrived`` event of each
packet, whose ``delay_s`` is the sum of the delays of the two legs of its path as the engine judged
it. The channel of these scenarios is free space between isotropic antennas, so the packets are not
delivered; a delay is fixed by the geometry alone, and it is the arrival that is read.

Why a terminal stands beside each gateway. A gateway is a ``Feeder Station``, joined to the
satellite by its ``Feeder Link``; the beams of a satellite carry the ``Service Link`` s of its
terminals, and the engine traces what the ground observes of the satellites for a terminal alone —
a ``Feeder Station`` is not observed (ADR-0015, "The beams, the handover between satellites and the
measures, as built"). The satellite's link to a place on the ground is one geometry whatever stands
there, so the terminal beside a gateway traces the slant range and the one-way delay of the
gateway's link as the engine computes them; that the gateway's own leg in a packet's path is the
same is held by a test, which reads the leg from the packet's arrival.

Where the figures come from:

* TR 38.811 V15.4.0, Table 5.3.2.1-1 (a satellite at 35,786 km) and Table
  5.3.4.1-1 (the low orbits at 600 km and 1,500 km and the medium orbit at 10,000 km):
  the distance and the delay from the satellite to a terminal at 10°, to a gateway at 5° and to a
  terminal at the zenith; for a bent-pipe satellite the one-way delay and the round trip over the
  path gateway–satellite–terminal–satellite–gateway, which is twice the one-way delay; and for a
  regenerative satellite the one-way delay to the terminal and twice that;
* TR 38.821 V16.2.0, Table 4.2-2 and Table 7.1-1: for the geostationary orbit and the low orbits
  at 600 km and 1,200 km, with both links at the minimum elevation of 10°, the greatest distance
  between the satellite and a terminal and the greatest round trip delay of a transparent payload,
  and the least round trip delay, both links at the zenith;
* TR 38.821 V16.2.0, Tables 6.1.1.2-1 and 6.1.1.2-2: the coupling loss of the thirty cases of
  Table 6.1.1.1-9, as ``tests/test_satellite/test_ntn_channel.py`` types them in.

What the reports assume that the model does not. Each is far inside the tolerance, and is said
here and held by a test so that no one takes it for a defect of the model:

* the tables of clause 5.3 of TR 38.811 are distances over a speed of light rounded to 300,000
  km a second, which makes every delay they print 0.069 percent smaller than the same distance
  over the 299,792,458 m/s that TR 38.821 names (Note 4 of Table 4.2-2) and the model uses;
* the same tables were computed on a sphere of 6,378 km — their distances agree with that radius
  to 0.1 km — while clause 6.6.2 of the same report, TR 38.821 and the model take 6,371 km, which
  makes the model's distance, and so its delay, smaller by up to 0.04 percent;
* TR 38.821 prints, for the orbit at 1,200 km, a greatest round trip of 41.77 ms where four times
  the distance it prints in the same table over the speed of light it names gives 41.78 ms, and
  prints the least round trip at 600 km as the round figure 8 ms, where four legs of 600 km give
  8.005 ms.

The ``Regenerative Payload`` is not built in the engine (N5): its figures are set beside the delay
of the service link, which is what they are by the report's definition, and are reported here and
not part of the pass. The coupling loss is drawn, so it is read at the settings the test of the
channel uses — seed 2024, 40 terminals in each of the 19 beams — where a median moves by up to
0.4 dB from one seed to the next; the tolerance of 2 dB stands well above that.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

from wsim.compiler import compile_scenario
from wsim.contracts import LinkRole, NodeRole, ScenarioSpec
from wsim.contracts.constellation import Constellation, FeederStation, OrbitalShell
from wsim.contracts.models import GroundOrigin
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.ntn_channel import CalibrationCase, calibration_cases, coupling_loss_statistics
from wsim.engine_ref.orbits import EARTH_RADIUS_M
from wsim.store.rng import SeededRng

from .support import KA_BAND, S_BAND, satellite_node
from .test_ntn_channel import DL_COUPLING_LOSS, UL_COUPLING_LOSS

SPEED_OF_LIGHT_MPS = 299_792_458.0
#: The speed of light the tables of clause 5.3 of TR 38.811 computed with, in m/s.
TR_38_811_SPEED_OF_LIGHT_MPS = 300_000_000.0
GEOMETRY_EVENT = "satellite_geometry"
SIGNAL_ARRIVED = "signal_arrived"
#: The pass of Q49: one percent on a delay or a distance, two decibels on a median of coupling loss.
DELAY_TOLERANCE = 0.01
COUPLING_LOSS_TOLERANCE_DB = 2.0
#: The seed and the terminals a beam at which the medians of the coupling loss are read.
CALIBRATION_SEED = 2024
TERMINALS_A_BEAM = 40
CONSTELLATION_REF = "comparison-3gpp@1.0.0"

#: The places the reports tabulate, as the nodes of the comparison stand: a terminal at 10°, a
#: gateway at 5°, a gateway at 10°, and a terminal and a gateway at the zenith.
TERMINAL_10 = "terminal at 10 degrees"
GATEWAY_5 = "gateway at 5 degrees"
GATEWAY_10 = "gateway at 10 degrees"
ZENITH = "the zenith"


# ---------------------------------------------------------------------------
# The figures of the reports
# ---------------------------------------------------------------------------

#: The five orbits the two reports tabulate delays for, by altitude in km.
ORBITS_KM: dict[str, float] = {
    "GEO": 35_786.0,
    "LEO-600": 600.0,
    "LEO-1200": 1200.0,
    "LEO-1500": 1500.0,
    "MEO-10000": 10_000.0,
}


@dataclass(frozen=True)
class ReportFigure:
    """One figure a report prints for one orbit: a delay in ms or a distance in km. Where the
    report prints a distance beside the delay, ``distance_km`` is that distance."""

    source: str
    orbit: str
    what: str
    printed: float
    unit: str
    distance_km: float | None = None


TABLE_GEO = "TR 38.811 Table 5.3.2.1-1"
TABLE_NGSO = "TR 38.811 Table 5.3.4.1-1"
TABLE_38_821 = "TR 38.821 Tables 4.2-2 and 7.1-1"
TABLE_38_811_SOURCES = (TABLE_GEO, TABLE_NGSO)

#: What one table of TR 38.811 prints, by the quantity: its distance in km and its delay in ms.
_TR_38_811_ROWS: dict[tuple[str, str], dict[str, tuple[float, float]]] = {
    (TABLE_GEO, "GEO"): {
        TERMINAL_10: (40_586.0, 135.286),
        GATEWAY_5: (41_126.6, 137.088),
        f"terminal at {ZENITH}": (35_786.0, 119.286),
        "bent pipe, one way": (81_712.6, 272.375),
        "bent pipe, round trip": (163_425.3, 544.751),
        "regenerative, one way": (40_586.0, 135.286),
        "regenerative, round trip": (81_172.0, 270.572),
    },
    (TABLE_NGSO, "LEO-600"): {
        TERMINAL_10: (1932.24, 6.440),
        GATEWAY_5: (2329.01, 7.763),
        f"terminal at {ZENITH}": (600.0, 2.0),
        "bent pipe, one way": (4261.2, 14.204),
        "bent pipe, round trip": (8522.5, 28.408),
        "regenerative, one way": (1932.24, 6.44),
        "regenerative, round trip": (3864.48, 12.88),
    },
    (TABLE_NGSO, "LEO-1500"): {
        TERMINAL_10: (3647.5, 12.158),
        GATEWAY_5: (4101.6, 13.672),
        f"terminal at {ZENITH}": (1500.0, 5.0),
        "bent pipe, one way": (7749.2, 25.83),
        "bent pipe, round trip": (15_498.4, 51.661),
        "regenerative, one way": (3647.5, 12.16),
        "regenerative, round trip": (7295.0, 24.32),
    },
    (TABLE_NGSO, "MEO-10000"): {
        TERMINAL_10: (14_018.16, 46.727),
        GATEWAY_5: (14_539.4, 48.464),
        f"terminal at {ZENITH}": (10_000.0, 33.333),
        "bent pipe, one way": (28_557.6, 95.192),
        "bent pipe, round trip": (57_115.2, 190.38),
        "regenerative, one way": (14_018.16, 46.73),
        "regenerative, round trip": (28_036.32, 93.45),
    },
}

#: TR 38.821, Table 4.2-2: by orbit, the greatest distance to a terminal and the greatest round
#: trip delay of a transparent payload, both links at 10°.
_TR_38_821_GREATEST: dict[str, tuple[float, float]] = {
    "GEO": (40_581.0, 541.46),
    "LEO-600": (1932.0, 25.77),
    "LEO-1200": (3131.0, 41.77),
}

#: TR 38.821, Table 7.1-1: by orbit, the least round trip delay of a transparent payload, both
#: links at the zenith, in ms.
_TR_38_821_LEAST_MS: dict[str, float] = {"GEO": 477.48, "LEO-600": 8.0}


def _figures() -> tuple[ReportFigure, ...]:
    """Every figure the two reports print for the orbits above, as the comparison reads them."""
    figures = [
        ReportFigure(source, orbit, f"distance to a {what}", distance_km, "km", distance_km)
        for (source, orbit), row in _TR_38_811_ROWS.items()
        for what, (distance_km, _) in row.items()
        if what in (TERMINAL_10, GATEWAY_5, f"terminal at {ZENITH}")
    ]
    figures.extend(
        ReportFigure(source, orbit, what, delay_ms, "ms", distance_km)
        for (source, orbit), row in _TR_38_811_ROWS.items()
        for what, (distance_km, delay_ms) in row.items()
    )
    for orbit, (distance_km, round_trip_ms) in _TR_38_821_GREATEST.items():
        figures.append(
            ReportFigure(TABLE_38_821, orbit, "greatest distance to a terminal", distance_km, "km")
        )
        figures.append(
            ReportFigure(
                TABLE_38_821,
                orbit,
                "transparent, greatest round trip, both links at 10 degrees",
                round_trip_ms,
                "ms",
            )
        )
    figures.extend(
        ReportFigure(
            TABLE_38_821,
            orbit,
            f"transparent, least round trip, both links at {ZENITH}",
            least_ms,
            "ms",
        )
        for orbit, least_ms in _TR_38_821_LEAST_MS.items()
    )
    return tuple(figures)


FIGURES = _figures()


# ---------------------------------------------------------------------------
# A run per orbit, on the sphere where the reports put the nodes
# ---------------------------------------------------------------------------


def central_angle_deg(altitude_m: float, elevation_deg: float) -> float:
    """How far round the Earth a place stands from the point beneath a satellite at
    ``altitude_m`` that it sees at ``elevation_deg``: by the law of sines in the triangle of the
    satellite, the centre of the Earth and the place, ``cos(ε + ψ) = R·cos ε / (R + h)``."""
    radius_m = EARTH_RADIUS_M + altitude_m
    cosine = EARTH_RADIUS_M * math.cos(math.radians(elevation_deg)) / radius_m
    return math.degrees(math.acos(cosine)) - elevation_deg


def on_the_sphere(angle_deg: float) -> tuple[float, float, float]:
    """The ``position_m`` of a place on the sphere of the model, ``angle_deg`` round the Earth
    east of the origin of the scenario, which stands on the equator: metres east and metres down
    from the plane tangent to the sphere at the origin, so that the place is on the sphere and
    not above it."""
    angle = math.radians(angle_deg)
    return (
        EARTH_RADIUS_M * math.sin(angle),
        0.0,
        -EARTH_RADIUS_M * (1.0 - math.cos(angle)),
    )


def equatorial_constellation(altitude_km: float) -> Constellation:
    """One satellite over the meridian of the scenario's origin, on the equator, at the start of
    the simulation. A gateway is in its sight from 4 degrees of elevation, so that the gateway
    TR 38.811 places at 5 degrees is reached; its ``Feeder Station`` stands beneath it."""
    return Constellation(
        constellation_id="comparison-3gpp",
        version="1.0.0",
        name="对照用星座",
        payload="transparent",
        service_band="S",
        feeder_band="Ka",
        shells=(
            OrbitalShell.model_validate(
                {
                    "shell_id": "equatorial",
                    "altitude_km": altitude_km,
                    "inclination_deg": 0.0,
                    "plane_count": 1,
                    "satellites_per_plane": 1,
                    "phase_offset_deg": 90.0,
                }
            ),
        ),
        feeder_stations=(
            FeederStation(station_id="beneath", latitude_deg=0.0, longitude_deg=90.0),
        ),
        min_elevation_deg=4.0,
    )


#: The three paths a packet takes, each named by its ends: ``(terminal node, gateway node)``.
PATHS: dict[str, tuple[str, str]] = {
    f"{TERMINAL_10} to {GATEWAY_5}": ("ue", "gw-5"),
    f"{TERMINAL_10} to {GATEWAY_10}": ("ue", "gw-10"),
    f"{ZENITH} to {ZENITH}": ("ue-0", "gw-0"),
}


def terminal_beside(gateway_id: str) -> str:
    """The terminal that stands at the place of the gateway ``gateway_id`` and traces the geometry
    of its link, as the module says."""
    return f"ue-beside-{gateway_id}"


def comparison_scenario(altitude_km: float) -> ScenarioSpec:
    """The nodes of the comparison under one satellite, and one packet each way over each path.

    A terminal stands at 10° east of the point beneath the satellite, a gateway at 5° west of it
    and another at 10° west of it, and a terminal and a gateway at the point itself. Beside each
    gateway stands a terminal at its place, joined to the satellite by a ``Service Link`` and
    sending nothing: it traces what the gateway, a ``Feeder Station`` the engine does not observe,
    would see of the satellite. Each pair is joined to the satellite by its ``Service Link`` and its
    ``Feeder Link``, one radio path under a transparent payload. Each sender has a TDMA slot of its
    own in a frame of 10 ms, so every packet leaves in the first two frames of the run; the run
    lasts a second, longer than the round trip of the geostationary orbit.
    """
    altitude_m = altitude_km * 1000.0
    slots = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
    builder = ScenarioBuilder("comparison-3gpp", duration_s=1.0)
    builder.with_propagation("prop.free_space.v1")
    terminals = {"ue": (0, TERMINAL_10), "ue-0": (6, ZENITH)}
    gateways = {"gw-5": (2, GATEWAY_5), "gw-10": (4, GATEWAY_10), "gw-0": (8, ZENITH)}
    beside = {terminal_beside(gateway): place for gateway, (_, place) in gateways.items()}
    places = {
        "gw-5": on_the_sphere(-central_angle_deg(altitude_m, 5.0)),
        "gw-10": on_the_sphere(-central_angle_deg(altitude_m, 10.0)),
        "gw-0": (0.0, 0.0, 20.0),
    }
    builder.with_profiles(
        *(
            profile(
                f"terminal-{node_id}",
                NodeRole.TERMINAL,
                interface("rf0", S_BAND, stack_params={**slots, "tx_slots": [slot]}),
            )
            for node_id, (slot, _) in terminals.items()
        ),
        *(
            profile(f"terminal-{node_id}", NodeRole.TERMINAL, interface("rf0", S_BAND))
            for node_id in beside
        ),
        *(
            profile(
                f"gateway-{node_id}",
                NodeRole.GATEWAY,
                interface("rf0", KA_BAND, stack_params={**slots, "tx_slots": [slot]}),
            )
            for node_id, (slot, _) in gateways.items()
        ),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            interface("feeder", KA_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node(
        "ue", "terminal-ue", position=on_the_sphere(central_angle_deg(altitude_m, 10.0))
    )
    for gateway, position in places.items():
        builder.with_node(gateway, f"gateway-{gateway}", position=position)
        builder.with_node(
            terminal_beside(gateway), f"terminal-{terminal_beside(gateway)}", position=position
        )
    builder.with_node("ue-0", "terminal-ue-0", position=(0.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node(shell_id="equatorial")
    for terminal in (*terminals, *beside):
        builder.with_link(
            terminal,
            "rf0",
            "sat-1",
            "service",
            link_id=f"service-up-{terminal}",
            role=LinkRole.SERVICE,
        )
        builder.with_link(
            "sat-1",
            "service",
            terminal,
            "rf0",
            link_id=f"service-down-{terminal}",
            role=LinkRole.SERVICE,
        )
    for gateway in gateways:
        builder.with_link(
            gateway, "rf0", "sat-1", "feeder", link_id=f"feeder-up-{gateway}", role=LinkRole.FEEDER
        )
        builder.with_link(
            "sat-1",
            "feeder",
            gateway,
            "rf0",
            link_id=f"feeder-down-{gateway}",
            role=LinkRole.FEEDER,
        )
    for terminal, gateway in PATHS.values():
        for direction, source, destination in (
            ("up", terminal, gateway),
            ("down", gateway, terminal),
        ):
            builder.with_flow(
                f"{direction}-{source}-{destination}",
                source,
                destination,
                rate_pps=1.0,
                packet_size_bytes=64,
                mcs=0,
                start_s=0.0,
                stop_s=0.5,
            )
    return builder.build().model_copy(
        update={
            "constellation_ref": CONSTELLATION_REF,
            "ground_origin": GroundOrigin(latitude_deg=0.0, longitude_deg=90.0),
        }
    )


@pytest.fixture(scope="module")
def runs() -> Iterator[Mapping[str, Mapping[str, Any]]]:
    """Each orbit's scenario run for one second on the reference engine, and what it traced: by
    orbit, the elevation, the slant range and the one-way delay of each terminal's link to the
    satellite at the start of the run, and the delay of the path of each packet at its arrival."""
    results: dict[str, dict[str, Any]] = {}
    for orbit, altitude_km in ORBITS_KM.items():
        spec = comparison_scenario(altitude_km)
        adapter = ReferenceDiscreteEventAdapter()
        adapter.prepare(
            compile_scenario(
                spec,
                reference_capability_manifest(),
                constellations={
                    ("comparison-3gpp", "1.0.0"): equatorial_constellation(altitude_km)
                },
            ),
            {},
            spec.base_seed,
        )
        adapter.step_until(spec.duration_s)
        events = adapter.collect_trace_events()
        at_start = {
            event.target_id.removeprefix("node:"): event.payload
            for event in events
            if event.event_kind == GEOMETRY_EVENT and event.sim_time_s == 0.0
        }
        arrivals = {
            event.payload["flow_packet_id"].split("#")[0]: event.payload["delay_s"]
            for event in events
            if event.event_kind == SIGNAL_ARRIVED
            and event.payload["flow_packet_id"].endswith("#000001")
        }
        results[orbit] = {
            "nodes": at_start,
            "paths_s": {
                path: (arrivals[f"up-{terminal}-{gateway}"], arrivals[f"down-{gateway}-{terminal}"])
                for path, (terminal, gateway) in PATHS.items()
            },
        }
    yield results


#: The terminal that stands at each place the reports tabulate: the report's own terminal, or the
#: one beside a gateway, which traces the geometry of the gateway's link.
NODE_AT = {
    TERMINAL_10: "ue",
    GATEWAY_5: terminal_beside("gw-5"),
    GATEWAY_10: terminal_beside("gw-10"),
    f"terminal at {ZENITH}": "ue-0",
}
DISTANCE_PREFIX = "distance to a "
PATH_OF = {
    "bent pipe": f"{TERMINAL_10} to {GATEWAY_5}",
    "transparent, greatest round trip, both links at 10 degrees": f"{TERMINAL_10} to {GATEWAY_10}",
    f"transparent, least round trip, both links at {ZENITH}": f"{ZENITH} to {ZENITH}",
}


def model_figure(result: Mapping[str, Any], figure: ReportFigure) -> float:
    """The model's value for ``figure``, in the unit the report prints it in, read from the
    result of the orbit's run.

    The slant range and the one-way delay of a link are what the terminal at that place on the
    ground traced at the start: the report's own terminal, or the one beside a gateway, which
    stands at the gateway's place. The one-way delay of a path over a ``Transparent Payload`` is
    the ``delay_s`` of the packet the terminal sent, the sum of its two legs; a round trip is that
    packet's and the answer's, which returns the same way. A regenerative payload is the service
    link alone.
    """
    traced = result["nodes"]
    scale = 1000.0 if figure.unit == "ms" else 1.0

    def of(node_id: str, key: str) -> float:
        return float(traced[node_id][key])

    if figure.what in NODE_AT:
        return of(NODE_AT[figure.what], "one_way_delay_s") * scale
    if figure.what.startswith(DISTANCE_PREFIX):
        return of(NODE_AT[figure.what.removeprefix(DISTANCE_PREFIX)], "slant_range_m") / 1000.0
    if figure.what == "greatest distance to a terminal":
        return of("ue", "slant_range_m") / 1000.0
    if figure.what == "regenerative, one way":
        return of("ue", "one_way_delay_s") * scale
    if figure.what == "regenerative, round trip":
        return 2.0 * of("ue", "one_way_delay_s") * scale
    for name, path in PATH_OF.items():
        if figure.what.startswith(name):
            there, back = (float(delay) for delay in result["paths_s"][path])
            return (there if figure.what == "bent pipe, one way" else there + back) * scale
    raise AssertionError(f"no model figure for {figure.what!r}")


# ---------------------------------------------------------------------------
# The delay and the round trips, figure by figure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("orbit", ORBITS_KM)
def test_the_nodes_stand_where_the_reports_put_them(runs: Mapping[str, Any], orbit: str) -> None:
    """The comparison is worth what its placing is: as the engine sees the satellite from each place
    at the start of the run — traced by the terminal that stands there — the terminal stands at 10°,
    the gateway TR 38.811 names at 5°, the gateway TR 38.821 names at 10°, and the terminal at the
    zenith at 90°."""
    elevations = {node_id: node["elevation_deg"] for node_id, node in runs[orbit]["nodes"].items()}

    assert elevations["ue"] == pytest.approx(10.0, abs=1e-6)
    assert elevations[terminal_beside("gw-5")] == pytest.approx(5.0, abs=1e-6)
    assert elevations[terminal_beside("gw-10")] == pytest.approx(10.0, abs=1e-6)
    assert elevations["ue-0"] == pytest.approx(90.0, abs=1e-6)


def test_every_packet_reached_its_gateway_over_the_two_legs(runs: Mapping[str, Any]) -> None:
    """Each path's delay is the sum of the delays of its two legs: the packet sent and the answer
    return the same way, and what each traced equals the one-way delay of the terminal's link added
    to the gateway's, read from the terminal that stands at the gateway's place, as both traced them
    at the start. So the gateway's own leg in a packet's path is the geometry of its place, which is
    what the terminal beside it traces for the reports' figures. The packets leave milliseconds
    apart, and the satellite moves a few hundred metres meanwhile, so the figures agree to a part in
    a hundred thousand and not to the last digit."""
    for orbit, result in runs.items():
        nodes = result["nodes"]
        for path, (there, back) in result["paths_s"].items():
            terminal, gateway = PATHS[path]
            assert there == pytest.approx(back, rel=1e-6)
            assert there == pytest.approx(
                nodes[terminal]["one_way_delay_s"]
                + nodes[terminal_beside(gateway)]["one_way_delay_s"],
                rel=1e-5,
            ), orbit


@pytest.mark.parametrize(
    "figure",
    FIGURES,
    ids=lambda figure: f"{figure.source.split()[-1]}-{figure.orbit}-{figure.what}",
)
def test_the_delay_and_the_round_trips_are_within_one_percent_of_3gpp(
    runs: Mapping[str, Mapping[str, Any]], figure: ReportFigure
) -> None:
    """Q49: at every elevation the reports tabulate, the delay of the model within one percent of
    the printed value, and the round trips of the ``Transparent Payload`` within one percent of
    those of TR 38.821. The regenerative figures are set beside the service link and reported, as
    the engine builds no ``Regenerative Payload`` yet."""
    model = model_figure(runs[figure.orbit], figure)

    assert model == pytest.approx(figure.printed, rel=DELAY_TOLERANCE), (
        f"{figure.source}, {figure.orbit}, {figure.what}: the model gives {model:.6g} {figure.unit}"
        f" where the report prints {figure.printed} {figure.unit},"
        f" {abs(model / figure.printed - 1.0) * 100:.3f} percent apart (tolerance"
        f" {DELAY_TOLERANCE * 100:g} percent)"
    )


# ---------------------------------------------------------------------------
# The median of the coupling loss, case by case
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", calibration_cases(), ids=lambda case: case.case_id)
def test_the_median_coupling_loss_is_within_two_db_of_tr_38_821(case: CalibrationCase) -> None:
    """Q49: the median of the downlink coupling loss within 2 dB of the 50 percent column of TR
    38.821 Table 6.1.1.2-1, for every case of Table 6.1.1.1-9; the uplink is set beside Table
    6.1.1.2-2 and reported under the same tolerance."""
    for direction, printed, table in (
        ("downlink", DL_COUPLING_LOSS, "6.1.1.2-1"),
        ("uplink", UL_COUPLING_LOSS, "6.1.1.2-2"),
    ):
        statistics = coupling_loss_statistics(
            case,
            SeededRng(CALIBRATION_SEED, f"ntn-calibration/{case.case_id}/{direction}"),
            direction=direction,
            ues_per_beam=TERMINALS_A_BEAM,
        )
        printed_5, printed_50, printed_95 = printed[case.case_id]
        assert abs(statistics.percentile_50_db - printed_50) <= COUPLING_LOSS_TOLERANCE_DB, (
            f"{case.case_id} {direction}, TR 38.821 Table {table}: the model gives a median of"
            f" {statistics.percentile_50_db:.2f} dB, with 5 and 95 percent at"
            f" {statistics.percentile_5_db:.2f} and {statistics.percentile_95_db:.2f} dB, where the"
            f" report prints {printed_5}, {printed_50} and {printed_95} dB"
        )


def test_the_delays_of_tr_38_811_are_its_distances_over_300_000_km_a_second() -> None:
    """What the tables of clause 5.3 of TR 38.811 assumed: every delay they print is the distance
    they print beside it over a speed of light rounded to 300,000 km a second — not over the
    299,792,458 m/s of TR 38.821, which would give a delay 0.069 percent longer. This is why the
    model's delays stand above the report's at one place, and it is held here so that the table of
    the design note says so truthfully."""
    for figure in FIGURES:
        if figure.source not in TABLE_38_811_SOURCES or figure.unit != "ms":
            continue
        assert figure.distance_km is not None
        over_the_rounded_speed_ms = (
            figure.distance_km * 1000.0 / TR_38_811_SPEED_OF_LIGHT_MPS * 1000.0
        )
        assert over_the_rounded_speed_ms == pytest.approx(figure.printed, rel=1e-3), figure
