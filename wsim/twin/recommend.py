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

from wsim.contracts import SiteBoundaryConfig, TwinSceneBundle, VenueObstacle
from wsim.contracts.errors import SchemaValidationError, SiteBoundaryLockedError
from wsim.contracts.twin import (
    StationCombinationCandidate,
    StationRecommendationRequest,
    StationRecommendationResponse,
)
from wsim.twin.estimator import LiveEditOverrides, LiveEstimator, stations_and_terminals

__all__ = ["MAX_CANDIDATES", "StationRecommender"]

#: The most stations a search considers switching: twice this many ways of staffing exist.
MAX_CANDIDATES = 12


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

        ``boundary`` is the ``Live Site`` boundary of the venue; a locked station is never a
        candidate, and naming one in ``candidate_station_ids`` is refused with
        :class:`~wsim.contracts.SiteBoundaryLockedError`.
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
        if len(candidates) > MAX_CANDIDATES:
            raise SchemaValidationError(
                f"a search considers at most {MAX_CANDIDATES} stations to switch, not"
                f" {len(candidates)}: name fewer candidates",
                details={
                    "candidates": len(candidates),
                    "maximum": MAX_CANDIDATES,
                    "reason": "too_many_candidates",
                },
            )
        with_everything = self._assess(
            scene, obstacles, terminals, stations, (), request.min_rsrp_dbm
        )
        scale = float(with_everything["mean_throughput"] or 0.0)
        considered: list[StationCombinationCandidate] = []
        for size in range(len(candidates) + 1):
            if len(considered) >= request.max_combinations:
                break
            for switched_off in itertools.combinations(candidates, size):
                if len(considered) >= request.max_combinations:
                    break
                considered.append(
                    self._candidate(
                        scene, obstacles, terminals, stations, switched_off, request, scale
                    )
                )
        considered.sort(key=lambda item: (not item.feasible, -item.score, item.station_ids))
        feasible = [item for item in considered if item.feasible]
        return StationRecommendationResponse(
            candidates=tuple(considered),
            recommended=feasible[0] if feasible else None,
            combinations_evaluated=len(considered),
            is_estimate=True,
        )

    def _candidate(
        self,
        scene: TwinSceneBundle,
        obstacles: Sequence[VenueObstacle],
        terminals: tuple[str, ...],
        stations: tuple[str, ...],
        switched_off: Sequence[str],
        request: StationRecommendationRequest,
        scale: float,
    ) -> StationCombinationCandidate:
        assessed = self._assess(
            scene, obstacles, terminals, stations, switched_off, request.min_rsrp_dbm
        )
        coverage = float(assessed["coverage"] or 0.0)
        throughput = float(assessed["mean_throughput"] or 0.0)
        left_on = tuple(station for station in stations if station not in switched_off)
        feasible = coverage >= request.target_coverage_ratio and (
            throughput >= request.min_effective_throughput_mbps
        )
        # A way that covers more and carries more is better; among equals, the one that leaves
        # fewer stations on is better, which is what the search is for.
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

    def _assess(
        self,
        scene: TwinSceneBundle,
        obstacles: Sequence[VenueObstacle],
        terminals: tuple[str, ...],
        stations: tuple[str, ...],
        switched_off: Sequence[str],
        min_rsrp_dbm: float,
    ) -> dict[str, float | None]:
        """One way of staffing the scene, as the estimate sees it: how much of the scene is
        covered at ``min_rsrp_dbm``, and what a terminal gets on average."""
        estimate = self._estimator.estimate(
            scene,
            obstacles,
            overrides=LiveEditOverrides(enabled={station: False for station in switched_off}),
        )
        covered = sum(
            1 for item in estimate["terminals"] if (item["rsrp_dbm"] or -math.inf) >= min_rsrp_dbm
        )
        return {
            "coverage": covered / len(terminals) if terminals else 1.0,
            "mean_throughput": (
                estimate["effective_throughput_mbps"] / len(terminals) if terminals else 0.0
            ),
            "mean_rsrp": estimate["mean_rsrp_dbm"],
        }
