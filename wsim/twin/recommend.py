"""Which base stations to leave on: a constrained search over the ways a scene can be staffed.

A scene with several ``Base Station`` s can be staffed in many ways: each station is on or off.
:class:`StationRecommender` looks through those ways for the ones that still cover the terminals
and still carry their traffic, and ranks them. It is a search over *estimates*: each way is
assessed with the same link budget the live estimate uses (``wsim.twin.estimator``), never by a
run, and every number it returns says so.

Two constraints are never relaxed. The stations a venue's ``SiteBoundaryConfig`` locks belong to
its ``Live Site``: they are never offered to be switched off, and a request that names one of them
as a candidate is refused before anything is assessed. And a station that is not a candidate stays
on in every way considered.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from wsim.contracts import SiteBoundaryConfig, TwinSceneBundle, VenueObstacle
from wsim.contracts.errors import SchemaValidationError, SiteBoundaryLockedError
from wsim.contracts.twin import (
    StationCombinationCandidate,
    StationRecommendationRequest,
    StationRecommendationResponse,
)
from wsim.twin._radio import LinkBudget, Transmitter, link_budget, transmitters_of
from wsim.twin.estimator import (
    _STATION_ROLES,
    LiveEstimator,
    _estimate_network,
    _jammers,
    _jamming_budget,
    _positions,
    nodes_in_service,
    stations_and_terminals,
)

__all__ = ["MAX_CANDIDATES", "MAX_GREEDY_CANDIDATES", "StationRecommender"]

#: Exhaustive enumeration threshold: up to 12 candidates are searched exhaustively; beyond 12 the
#: recommender automatically switches to deterministic greedy elimination + 1-swap refinement.
MAX_CANDIDATES = 12
#: Hard upper bound for scalable greedy search.
MAX_GREEDY_CANDIDATES = 256


@dataclass(frozen=True)
class _SnapshotCache:
    """Precomputed T x S link budget & jammer baseline at one virtual time ``at_s``."""

    at_s: float
    in_service: dict[str, bool]
    transmitters: tuple[Transmitter, ...]
    heard: LinkBudget
    jammers: tuple[Transmitter, ...]
    jammer_duties: tuple[float, ...]
    jam_heard: LinkBudget | None


class StationRecommender:
    """Searches the ways a scene's base stations can be left on, and ranks them."""

    def __init__(self, estimator: LiveEstimator | None = None) -> None:
        self._estimator = estimator if estimator is not None else LiveEstimator()

    def recommend(
        self,
        scene: TwinSceneBundle,
        obstacles: Sequence[VenueObstacle],
        request: StationRecommendationRequest,
        *,
        boundary: SiteBoundaryConfig | None = None,
    ) -> StationRecommendationResponse:
        """The ways of staffing ``scene`` that a request considers, best first.

        Precomputes the ``T x S`` received-power matrix once per sampled timestamp and slices
        active station columns for each candidate subset (10-100x faster than repeated ray
        casting). Evaluates all subsets exhaustively up to :data:`MAX_CANDIDATES` candidates and
        switches automatically to deterministic greedy backward elimination + 1-swap refinement
        when more candidates are present.
        """
        stations, terminals = stations_and_terminals(scene.scenario)
        if not stations:
            raise SchemaValidationError(
                "the scene has no base station to recommend anything about",
                details={"reason": "no_base_station"},
            )
        locked = frozenset(boundary.locked_node_ids if boundary is not None else ())
        named = tuple(request.candidate_station_ids)
        refused = sorted(set(named) & locked)
        if refused:
            raise SiteBoundaryLockedError(
                "the base stations named to be switched off belong to the Live Site, which is"
                f" read and never changed: {', '.join(refused)}",
                details={"locked_node_ids": refused, "reason": "locked_station_candidate"},
            )
        unknown = sorted(set(named) - set(stations))
        if unknown:
            raise SchemaValidationError(
                f"the scene has no base station {', '.join(unknown)}",
                details={"unknown_station_ids": unknown, "reason": "unknown_station"},
            )
        candidates = tuple(station for station in (named or stations) if station not in locked)
        if len(candidates) > MAX_GREEDY_CANDIDATES:
            raise SchemaValidationError(
                f"a search considers at most {MAX_GREEDY_CANDIDATES} stations to switch, not"
                f" {len(candidates)}: name fewer candidates",
                details={
                    "candidates": len(candidates),
                    "maximum": MAX_GREEDY_CANDIDATES,
                    "reason": "too_many_candidates",
                },
            )
        sample_times = request.sample_times_s if request.sample_times_s else (0.0,)
        snapshots = tuple(
            self._precompute_snapshot(scene, obstacles, terminals, at_s) for at_s in sample_times
        )
        with_everything = self._assess_cached(
            scene, snapshots, terminals, stations, (), request.min_rsrp_dbm
        )
        scale = float(with_everything["mean_throughput"] or 0.0)
        if len(candidates) <= MAX_CANDIDATES:
            considered = self._exhaustive_search(
                scene, snapshots, terminals, stations, candidates, request, scale
            )
        else:
            considered = self._greedy_swap_search(
                scene, snapshots, terminals, stations, candidates, request, scale
            )
        considered.sort(key=lambda item: (not item.feasible, -item.score, item.station_ids))
        feasible = [item for item in considered if item.feasible]
        return StationRecommendationResponse(
            candidates=tuple(considered),
            recommended=feasible[0] if feasible else None,
            combinations_evaluated=len(considered),
            is_estimate=True,
        )

    def _precompute_snapshot(
        self,
        scene: TwinSceneBundle,
        obstacles: Sequence[VenueObstacle],
        terminals: tuple[str, ...],
        at_s: float,
    ) -> _SnapshotCache:
        scenario = scene.scenario
        in_service = nodes_in_service(scene, at_s)
        where = _positions(scenario, terminals, at_s, None)
        txs = tuple(
            transmitters_of(
                scenario, online=lambda node_id: in_service.get(node_id, True), roles=_STATION_ROLES
            )
        )
        heard = link_budget(
            where,
            txs,
            propagation=scenario.environment.propagation,
            obstacles=obstacles,
            cache=self._estimator.cache,
        )
        jammers, jammer_duties = _jammers(scenario, in_service, at_s)
        jam_heard = _jamming_budget(
            where, jammers, scenario.environment.propagation, obstacles, self._estimator.cache
        )
        return _SnapshotCache(
            at_s=at_s,
            in_service=in_service,
            transmitters=txs,
            heard=heard,
            jammers=tuple(jammers),
            jammer_duties=tuple(jammer_duties),
            jam_heard=jam_heard,
        )

    def _exhaustive_search(
        self,
        scene: TwinSceneBundle,
        snapshots: tuple[_SnapshotCache, ...],
        terminals: tuple[str, ...],
        stations: tuple[str, ...],
        candidates: tuple[str, ...],
        request: StationRecommendationRequest,
        scale: float,
    ) -> list[StationCombinationCandidate]:
        considered: list[StationCombinationCandidate] = []
        for size in range(len(candidates) + 1):
            if len(considered) >= request.max_combinations:
                break
            for switched_off in itertools.combinations(candidates, size):
                if len(considered) >= request.max_combinations:
                    break
                considered.append(
                    self._candidate_cached(
                        scene, snapshots, terminals, stations, switched_off, request, scale
                    )
                )
        return considered

    def _greedy_swap_search(
        self,
        scene: TwinSceneBundle,
        snapshots: tuple[_SnapshotCache, ...],
        terminals: tuple[str, ...],
        stations: tuple[str, ...],
        candidates: tuple[str, ...],
        request: StationRecommendationRequest,
        scale: float,
    ) -> list[StationCombinationCandidate]:
        """Deterministic backward elimination + 1-swap refinement for >12 candidate stations."""
        seen: set[frozenset[str]] = set()
        considered: list[StationCombinationCandidate] = []

        def evaluate(off_set: frozenset[str]) -> StationCombinationCandidate | None:
            if off_set in seen or len(considered) >= request.max_combinations:
                return None
            seen.add(off_set)
            ordered_off = tuple(sorted(off_set))
            cand = self._candidate_cached(
                scene, snapshots, terminals, stations, ordered_off, request, scale
            )
            considered.append(cand)
            return cand

        current_off: frozenset[str] = frozenset()
        best = evaluate(current_off)
        if best is None:
            return considered

        # Phase 1: greedy backward elimination (drop one station per step if feasible & better).
        while len(considered) < request.max_combinations:
            step_best_off: frozenset[str] | None = None
            step_best: StationCombinationCandidate | None = None
            for station in candidates:
                if station in current_off:
                    continue
                trial_off = current_off | {station}
                cand = evaluate(trial_off)
                if cand is None:
                    break
                if cand.feasible and (
                    step_best is None
                    or (cand.score, tuple(reversed(cand.station_ids)))
                    > (step_best.score, tuple(reversed(step_best.station_ids)))
                ):
                    step_best = cand
                    step_best_off = trial_off
            if step_best is None or step_best_off is None:
                break
            if best.feasible and step_best.score < best.score - 1e-12:
                break
            current_off = step_best_off
            best = step_best

        # Phase 2: 1-swap refinement around the greedy solution (swap one off with one on).
        if current_off and len(considered) < request.max_combinations:
            on_candidates = [s for s in candidates if s not in current_off]
            for off_s in sorted(current_off):
                for on_s in on_candidates:
                    if len(considered) >= request.max_combinations:
                        break
                    evaluate((current_off - {off_s}) | {on_s})
        return considered

    def _candidate_cached(
        self,
        scene: TwinSceneBundle,
        snapshots: tuple[_SnapshotCache, ...],
        terminals: tuple[str, ...],
        stations: tuple[str, ...],
        switched_off: Sequence[str],
        request: StationRecommendationRequest,
        scale: float,
    ) -> StationCombinationCandidate:
        assessed = self._assess_cached(
            scene, snapshots, terminals, stations, switched_off, request.min_rsrp_dbm
        )
        coverage = float(assessed["coverage"] or 0.0)
        throughput = float(assessed["mean_throughput"] or 0.0)
        left_on = tuple(station for station in stations if station not in switched_off)
        feasible = coverage >= request.target_coverage_ratio and (
            throughput >= request.min_effective_throughput_mbps
        )
        score = (
            coverage + (min(throughput / scale, 1.0) if scale > 0.0 else 0.0) - 0.001 * len(left_on)
        )
        return StationCombinationCandidate(
            station_ids=left_on,
            coverage_ratio=min(max(coverage, 0.0), 1.0),
            mean_effective_throughput_mbps=max(throughput, 0.0),
            mean_rsrp_dbm=assessed["mean_rsrp"],
            score=score,
            feasible=feasible,
            is_estimate=True,
        )

    def _assess_cached(
        self,
        scene: TwinSceneBundle,
        snapshots: tuple[_SnapshotCache, ...],
        terminals: tuple[str, ...],
        stations: tuple[str, ...],
        switched_off: Sequence[str],
        min_rsrp_dbm: float,
    ) -> dict[str, float | None]:
        off_set = frozenset(switched_off)
        coverages: list[float] = []
        throughputs: list[float] = []
        rsrps: list[float] = []
        for snap in snapshots:
            keep_cols = [
                idx for idx, tx in enumerate(snap.transmitters) if tx.node_id not in off_set
            ]
            sub_txs = tuple(snap.transmitters[idx] for idx in keep_cols)
            if keep_cols:
                sub_heard = LinkBudget(
                    received_dbm=snap.heard.received_dbm[:, keep_cols],
                    occlusion_db=snap.heard.occlusion_db[:, keep_cols],
                    occluding=tuple(
                        tuple(row[idx] for idx in keep_cols) for row in snap.heard.occluding
                    ),
                    transmitters=sub_txs,
                )
            else:
                empty = np.full((len(terminals), 0), -math.inf, dtype=np.float64)
                sub_heard = LinkBudget(
                    received_dbm=empty,
                    occlusion_db=np.zeros((len(terminals), 0), dtype=np.float64),
                    occluding=tuple(() for _ in terminals),
                    transmitters=(),
                )
            sub_in_service = {
                node_id: (False if node_id in off_set else active)
                for node_id, active in snap.in_service.items()
            }
            estimate: dict[str, Any] = _estimate_network(
                scene.scenario,
                stations,
                terminals,
                sub_txs,
                sub_heard,
                list(snap.jammers),
                list(snap.jammer_duties),
                snap.jam_heard,
                sub_in_service,
                snap.at_s,
            )
            covered = sum(
                1
                for item in estimate["terminals"]
                if (item["rsrp_dbm"] or -math.inf) >= min_rsrp_dbm
            )
            coverages.append(covered / len(terminals) if terminals else 1.0)
            throughputs.append(
                estimate["effective_throughput_mbps"] / len(terminals) if terminals else 0.0
            )
            if estimate["mean_rsrp_dbm"] is not None:
                rsrps.append(float(estimate["mean_rsrp_dbm"]))
        return {
            "coverage": float(np.mean(coverages)) if coverages else 1.0,
            "mean_throughput": float(np.mean(throughputs)) if throughputs else 0.0,
            "mean_rsrp": float(np.mean(rsrps)) if rsrps else None,
        }
