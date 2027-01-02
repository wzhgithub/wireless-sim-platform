"""The instant estimate of a live edit: what changes the moment a user changes something.

When a user edits a scene while it plays, the exact answer is a recomputation by the ``Simulation
Engine``, and that takes as long as a run takes. What is shown in the meantime is an *estimate*,
and :class:`LiveEstimator` makes it. It is arithmetic over the scene and the venue — a link budget
(:mod:`wsim.twin._radio`) from each ``Base Station`` that is in service to each ``Terminal Node``,
with the venue's bodies traced for what they cost a path — and nothing more: it has no traffic, no
scheduling and no randomness.

The estimate is deterministic: the same scene, the same venue and the same moment give the same
numbers on every host. Every result it returns says of itself that it is an estimate and where it
comes from, so that nothing it computes can be mistaken for what the engine computed.

The first estimate of a scene traces its paths; after it, a path is traced again only when one of
its ends has moved or the venue has changed. An edit that switches a station or changes a
parameter therefore answers at once, and an edit that moves one terminal retraces that terminal's
paths alone.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from wsim.compiler import expand_control_scope
from wsim.contracts import NodeRole, ScenarioSpec, TwinSceneBundle, VenueObstacle, VenueRoute
from wsim.engine_ref.physics import band_of, band_overlap_hz
from wsim.engine_ref.primitives import build_mobility, build_outage_rule
from wsim.twin._radio import (
    OcclusionCache,
    Transmitter,
    Vector,
    link_budget,
    noise_dbm,
    transmitters_of,
)

__all__ = [
    "COVERAGE_RSRP_DBM",
    "PROVENANCE",
    "LiveEstimator",
    "LiveEditOverrides",
    "nodes_in_service",
    "route_waypoints",
    "stations_and_terminals",
]

#: What every estimate says of itself: where it comes from, and what it is not.
PROVENANCE = (
    "estimate: a link budget over the scene and the venue's geometry, traced with the built-in ray"
    " caster. It is not what the Simulation Engine computed; the exact recomputation of this edit"
    " replaces it."
)

#: A terminal is covered where it hears its ``Serving Base Station`` at least this strongly.
COVERAGE_RSRP_DBM = -100.0

#: Bits per second of the first modulation and coding scheme the engine names; scheme ``m`` carries
#: twice as many, as the engine's built-in table does.
_MCS_FIRST_SCHEME_BPS = 1e6

_STATION_ROLES = ("gateway", "relay")


class LiveEditOverrides:
    """What a live edit changes, for the moment it takes effect: node overrides to apply on top of
    a scene before it is estimated.

    ``enabled`` says which nodes the edit switches on or off, and ``position_m`` where it moves
    them. Both are read as if the scene had said them, so that an estimate can be made before the
    scene itself is changed.
    """

    def __init__(
        self,
        *,
        enabled: Mapping[str, bool] | None = None,
        position_m: Mapping[str, Sequence[float]] | None = None,
    ) -> None:
        self.enabled = dict(enabled or {})
        self.position_m = {
            name: tuple(float(v) for v in where) for name, where in (position_m or {}).items()
        }


def route_waypoints(route: VenueRoute, node_position_m: Sequence[float]) -> dict[str, Any]:
    """The parameters that make a node follow ``route``, for ``mob.waypoints.v1``.

    A ``VenueRoute`` names its corners where they stand in the venue, in metres from the venue's
    origin. ``mob.waypoints.v1`` names them as offsets from the node's own ``position_m``, which is
    where the node sets out. The node's position is taken off each corner here: a route bound
    without that would send the node to the corner *and* away from its position by as much again.
    """
    origin = tuple(float(value) for value in node_position_m)
    return {
        "waypoints_m": [
            [corner[axis] - origin[axis] for axis in range(3)] for corner in route.waypoints_m
        ],
        "speed_mps": float(route.default_speed_mps),
        "closed_loop": bool(route.closed_loop),
    }


def stations_and_terminals(scenario: ScenarioSpec) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The ``Base Station`` node ids and the ``Terminal Node`` ids of a scenario, each in id
    order."""
    roles = {
        node_id: scenario.node_profiles[node.profile_id].role
        for node_id, node in scenario.nodes.items()
        if node.profile_id in scenario.node_profiles
    }
    return (
        tuple(sorted(n for n, role in roles.items() if role.value in _STATION_ROLES)),
        tuple(sorted(n for n, role in roles.items() if role is NodeRole.TERMINAL)),
    )


def nodes_in_service(
    scene: TwinSceneBundle, at_s: float, overrides: LiveEditOverrides | None = None
) -> dict[str, bool]:
    """Whether each node is in service at the virtual time ``at_s``.

    A node is in service unless a ``fault.node_outage.v1`` rule covers it at that moment, or a
    ``station_switch`` action of the scene's timeline switched it off and none has switched it on
    since. An edit's own overrides are applied last.
    """
    scenario = scene.scenario
    in_service = {node_id: True for node_id in scenario.nodes}
    for fault in scenario.faults.values():
        if fault.rule.type != "fault.node_outage.v1":
            continue
        window = build_outage_rule(fault.rule)
        if not window.contains(at_s):
            continue
        for node_id in expand_control_scope(fault.target_scope, scenario):
            in_service[node_id] = False
    for action in sorted(scene.timeline_actions, key=lambda item: item.at_s):
        if action.kind != "station_switch" or action.at_s > at_s:
            continue
        if action.target_id in in_service:
            in_service[action.target_id] = bool(action.params.get("on", True))
    if overrides is not None:
        for node_id, enabled in overrides.enabled.items():
            in_service[node_id] = enabled
    return in_service


class LiveEstimator:
    """Makes the instant estimate of a scene at one moment of its run."""

    def __init__(self, cache: OcclusionCache | None = None) -> None:
        """
        ``cache`` remembers what each path cost. One estimator, with one cache, serves one twin
        session, so that its paths are remembered from one edit to the next and never shared
        between two sessions.
        """
        self._cache = cache if cache is not None else OcclusionCache()

    @property
    def cache(self) -> OcclusionCache:
        """The paths this estimator remembers the cost of."""
        return self._cache

    def estimate(
        self,
        scene: TwinSceneBundle,
        venue_obstacles: Sequence[VenueObstacle],
        *,
        at_s: float = 0.0,
        overrides: LiveEditOverrides | None = None,
        engine_backend: str = "python_ref",
    ) -> dict[str, Any]:
        """The estimate of ``scene`` at the virtual time ``at_s``, with ``overrides`` applied.

        Returns what a user is shown at once: for every terminal, the ``Serving Base Station`` the
        link budget gives it, the reference-signal power and the signal-to-interference-and-noise
        ratio it is estimated to hear there, an effective throughput and a count of ``Physical
        Resource Block`` s, and whether it is covered; for every station, whether it is in service,
        how many terminals it serves and how full its resource blocks are; and for the network, the
        share of terminals covered. Every number is an estimate and the result says so.
        """
        started = time.perf_counter()
        scenario = scene.scenario
        stations, terminals = stations_and_terminals(scenario)
        in_service = nodes_in_service(scene, at_s, overrides)
        where = _positions(scenario, terminals, at_s, overrides)
        transmitters = transmitters_of(
            scenario, online=lambda node_id: in_service.get(node_id, True), roles=_STATION_ROLES
        )
        heard = link_budget(
            where,
            transmitters,
            propagation=scenario.environment.propagation,
            obstacles=venue_obstacles,
            cache=self._cache,
        )
        jammers, jammer_duties = _jammers(scenario, in_service, at_s)
        jam_heard = _jamming_budget(
            where, jammers, scenario.environment.propagation, venue_obstacles, self._cache
        )
        network = _estimate_network(
            scenario,
            stations,
            terminals,
            transmitters,
            heard,
            jammers,
            jammer_duties,
            jam_heard,
            in_service,
            at_s,
        )
        network.update(
            is_estimate=True,
            provenance=PROVENANCE,
            method="link_budget",
            engine_backend=engine_backend,
            edit_time_s=at_s,
            elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )
        return network


def _positions(
    scenario: ScenarioSpec,
    terminals: Sequence[str],
    at_s: float,
    overrides: LiveEditOverrides | None,
) -> Vector:
    """Where each terminal stands at ``at_s``: an exact function of its mobility and the time."""
    where = np.zeros((len(terminals), 3), dtype=np.float64)
    moved = overrides.position_m if overrides is not None else {}
    for row, node_id in enumerate(terminals):
        node = scenario.nodes[node_id]
        origin = np.asarray(moved.get(node_id, tuple(node.position_m)), dtype=np.float64)
        profile = scenario.node_profiles[node.profile_id]
        if profile.mobility.type == "mob.static.v1":
            where[row] = origin
            continue
        try:
            where[row] = build_mobility(profile.mobility).position_m(origin, at_s)
        except Exception:  # a mobility the engine would have refused places the node nowhere else
            where[row] = origin
    return where


def _jammers(
    scenario: ScenarioSpec, in_service: Mapping[str, bool], at_s: float
) -> tuple[tuple[Transmitter, ...], tuple[float, ...]]:
    """The jammers emitting at ``at_s`` and their effective duty cycles."""
    emitting: list[Transmitter] = []
    duties: list[float] = []
    for jammer_id in sorted(scenario.jammers):
        jammer = scenario.jammers[jammer_id]
        if not in_service.get(jammer.node_id, True):
            continue
        if jammer.start_s <= at_s and (jammer.stop_s is None or at_s < jammer.stop_s):
            profile = scenario.node_profiles[scenario.nodes[jammer.node_id].profile_id]
            interface = next(
                (item for item in profile.interfaces if item.interface_id == jammer.interface_id),
                None,
            )
            if interface is not None:
                emitting.append(
                    Transmitter(
                        node_id=jammer.node_id,
                        position_m=(
                            float(scenario.nodes[jammer.node_id].position_m[0]),
                            float(scenario.nodes[jammer.node_id].position_m[1]),
                            float(scenario.nodes[jammer.node_id].position_m[2]),
                        ),
                        tx_power_dbm=float(interface.tx_power_dbm),
                        center_freq_hz=float(interface.band_center_hz),
                        bandwidth_hz=float(interface.bandwidth_hz),
                        antenna=interface.antenna,
                        pointing_az_deg=float(interface.antenna.params.get("pointing_az_deg", 0.0)),
                        pointing_el_deg=float(interface.antenna.params.get("pointing_el_deg", 0.0)),
                    )
                )
                duty = (
                    float(jammer.waveform.params.get("duty_cycle", 1.0))
                    if jammer.waveform.type == "jammer.pulsed.v1"
                    else 1.0
                )
                duties.append(max(0.0, min(duty, 1.0)))
    return tuple(emitting), tuple(duties)


def _jamming_budget(
    where: Vector,
    jammers: Sequence[Transmitter],
    propagation: Any,
    obstacles: Sequence[VenueObstacle],
    cache: OcclusionCache,
) -> Any | None:
    """Link budget of active jammers at ``where``, keeping per-jammer bands separate."""
    if not jammers:
        return None
    return link_budget(where, jammers, propagation=propagation, obstacles=obstacles, cache=cache)


def _band_overlap_share(src: Transmitter, dst: Transmitter) -> float:
    """Fraction of ``src`` transmit power falling inside ``dst``'s passband."""
    s_low, s_high = band_of(src.center_freq_hz, src.bandwidth_hz)
    d_low, d_high = band_of(dst.center_freq_hz, dst.bandwidth_hz)
    overlap = float(band_overlap_hz(s_low, s_high, d_low, d_high))
    if overlap <= 0.0 or src.bandwidth_hz <= 0.0:
        return 0.0
    return overlap / src.bandwidth_hz


def _estimate_network(
    scenario: ScenarioSpec,
    stations: Sequence[str],
    terminals: Sequence[str],
    transmitters: Sequence[Transmitter],
    heard: Any,
    jammers: Sequence[Transmitter],
    jammer_duties: Sequence[float],
    jam_heard: Any | None,
    in_service: Mapping[str, bool],
    at_s: float,
) -> dict[str, Any]:
    station_of_column = [transmitter.node_id for transmitter in transmitters]
    prbs_of = _prb_totals(scenario)
    attached = {station: 0 for station in stations}
    blocks_used = {station: 0.0 for station in stations}
    rows: list[dict[str, Any]] = []
    rsrps: list[float] = []
    sinrs: list[float] = []
    covered = 0
    throughput_sum = 0.0
    for row, node_id in enumerate(terminals):
        if not transmitters:
            rows.append(_terminal(node_id, None, None, None, 0.0, 0, False, ()))
            continue
        best = int(np.argmax(heard.received_dbm[row]))
        serving = station_of_column[best]
        transmitter = transmitters[best]
        rsrp = float(heard.received_dbm[row][best])
        # What else is heard on the serving station's band: overlapping stations, overlapping
        # jammers weighted by duty cycle, and the receiver thermal noise floor.
        others = 0.0
        for column, other in enumerate(transmitters):
            if column == best:
                continue
            share = _band_overlap_share(other, transmitter)
            if share > 0.0:
                others += (10.0 ** (float(heard.received_dbm[row][column]) / 10.0)) * share
        jam_mw = 0.0
        if jam_heard is not None:
            for jam_col, (jammer, duty) in enumerate(zip(jammers, jammer_duties, strict=True)):
                share = _band_overlap_share(jammer, transmitter)
                if share > 0.0 and duty > 0.0:
                    jam_mw += (
                        (10.0 ** (float(jam_heard.received_dbm[row][jam_col]) / 10.0))
                        * share
                        * duty
                    )
        noise = 10.0 ** (noise_dbm(scenario, transmitter.bandwidth_hz) / 10.0)
        wanted = 10.0 ** (rsrp / 10.0)
        ratio = wanted / (others + jam_mw + noise)
        sinr = 10.0 * math.log10(ratio) if ratio > 0.0 else float("-inf")
        rate, need = _rate_of(scenario, node_id, transmitter, sinr, prbs_of.get(serving, 0))
        if rsrp >= COVERAGE_RSRP_DBM:
            covered += 1
        attached[serving] = attached.get(serving, 0) + 1
        blocks_used[serving] = blocks_used.get(serving, 0.0) + need
        throughput_sum += rate
        rsrps.append(rsrp)
        sinrs.append(sinr)
        rows.append(
            _terminal(
                node_id,
                serving,
                rsrp,
                sinr,
                rate,
                need,
                bool(heard.occlusion_db[row][best]),
                heard.occluding[row][best],
            )
        )
    return {
        "coverage_ratio": covered / len(terminals) if terminals else 1.0,
        "mean_rsrp_dbm": _mean(rsrps),
        "mean_sinr_db": _mean(sinrs),
        "effective_throughput_mbps": throughput_sum,
        "stations": [
            {
                "node_id": station,
                "online": bool(in_service.get(station, True)),
                "attached_terminals": attached.get(station, 0),
                "prb_utilization": (
                    min(blocks_used.get(station, 0.0) / prbs_of[station], 1.0)
                    if prbs_of.get(station)
                    else 0.0
                ),
            }
            for station in stations
        ],
        "terminals": rows,
    }


def _terminal(
    node_id: str,
    serving: str | None,
    rsrp: float | None,
    sinr: float | None,
    rate_mbps: float,
    prb_used: int,
    occluded: bool,
    occluding: tuple[str, ...],
) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "serving_node_id": serving,
        "rsrp_dbm": _finite(rsrp),
        "sinr_db": _finite(sinr),
        "effective_throughput_mbps": max(rate_mbps, 0.0),
        "prb_used": prb_used,
        "covered": rsrp is not None and rsrp >= COVERAGE_RSRP_DBM,
        "occluded": occluded,
        "occluding_obstacle_ids": list(occluding),
    }


def _prb_totals(scenario: ScenarioSpec) -> dict[str, int]:
    """The ``Physical Resource Block`` s of a slot, by the node whose interface schedules them:
    its own queue by ``mac.prb_ofdma.v1``, or the uplinks of its terminals by ``mac.ul_grant.v1``.
    """
    totals: dict[str, int] = {}
    for node_id, node in scenario.nodes.items():
        profile = scenario.node_profiles.get(node.profile_id)
        for interface in profile.interfaces if profile is not None else ():
            if interface.protocol_stack.type in {"mac.prb_ofdma.v1", "mac.ul_grant.v1"}:
                totals[node_id] = int(interface.protocol_stack.params.get("total_prbs", 0))
    return totals


def _rate_of(
    scenario: ScenarioSpec,
    node_id: str,
    serving: Transmitter,
    sinr_db: float,
    total_prbs: int,
) -> tuple[float, int]:
    """The effective throughput a terminal is estimated to get, in Mbit/s, and the blocks it needs.

    For each of its flows, what the channel could carry at the estimated ratio (Shannon), never
    more than what its modulation and coding scheme carries and never more than the flow offers.
    A terminal is served by none of its flows' interfaces' scheduler when its station schedules no
    resource blocks, and then needs none.
    """
    carried = 0.0
    needed = 0.0
    ratio = 10.0 ** (sinr_db / 10.0) if math.isfinite(sinr_db) else 0.0
    spectral = math.log2(1.0 + ratio)
    for flow in scenario.traffic_flows.values():
        if node_id not in (flow.src_node_id, flow.dst_node_id):
            continue
        capacity = serving.bandwidth_hz * spectral
        scheme = _MCS_FIRST_SCHEME_BPS * (2 ** int(flow.mcs))
        offered = float(flow.model.params.get("rate_pps", 0.0)) * flow.packet_size_bytes * 8.0
        carried += max(min(capacity, scheme, offered) if offered else 0.0, 0.0)
        demand = min(scheme, offered) if offered else 0.0
        if total_prbs and spectral > 0.0:
            needed += math.ceil(demand / (serving.bandwidth_hz * spectral) * total_prbs)
    return carried / 1e6, int(min(needed, total_prbs)) if total_prbs else 0


def _mean(values: Sequence[float]) -> float | None:
    finite = [value for value in values if math.isfinite(value)]
    return sum(finite) / len(finite) if finite else None


def _finite(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return float(value)
