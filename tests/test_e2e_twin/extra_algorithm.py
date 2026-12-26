"""An algorithm a research group might register while the platform runs: the fourth one.

It is a module of the tests so that registering an algorithm over HTTP has a real class to load
from the entrypoint its manifest names, as a group's own module would be. It estimates, by
sampling, the share of the ground around one station that a receiver covers — a Monte-Carlo
estimate, drawing every number from the seeded generator the platform hands it.
"""

from __future__ import annotations

import math
from typing import Any

from wsim.contracts import ConfidenceLevel, DeterministicRng, sha256_canonical
from wsim.contracts.protocols import AlgorithmBenchmarkPlugin
from wsim.contracts.twin import (
    AlgorithmBenchmarkInput,
    AlgorithmBenchmarkResult,
    AlgorithmMetric,
    AlgorithmPipelineStep,
)

#: The id and the version the algorithm is registered under.
PLUGIN_ID = "tests.coverage_share"
PLUGIN_VERSION = "1.0.0"
ENTRYPOINT = "test_e2e_twin.extra_algorithm:CoverageShareBenchmark"

#: The station's model. A terminal sends at 30 dBm; at 2.4 GHz the power has fallen by 40 dB one
#: metre from it, and by a further 35 dB for every ten times further (a path-loss exponent of 3.5,
#: as a campus of buildings has); a receiver makes out no less than -95 dBm.
TRANSMIT_POWER_DBM = 30.0
POWER_LOST_AT_A_METRE_DB = 40.0
PATH_LOSS_EXPONENT = 3.5
RECEIVER_FLOOR_DBM = -95.0


class CoverageShareBenchmark(AlgorithmBenchmarkPlugin):
    """The share of a square of ground around one station that a receiver covers, by sampling."""

    name = "Coverage share by sampling"
    metric_names = ("covered_share", "mean_received_dbm")

    def run_benchmark(
        self, inputs: AlgorithmBenchmarkInput, params: dict[str, Any], rng: DeterministicRng
    ) -> AlgorithmBenchmarkResult:
        points = int(params.get("points", 400))
        half_width_m = float(params.get("half_width_m", 300.0))
        covered = 0
        received_dbm: list[float] = []
        for _ in range(points):
            east = rng.uniform(-half_width_m, half_width_m)
            north = rng.uniform(-half_width_m, half_width_m)
            # A log-distance path: the power falls by the exponent for every ten times further.
            distance_m = max(math.hypot(east, north), 0.1)
            lost_db = POWER_LOST_AT_A_METRE_DB + 10.0 * PATH_LOSS_EXPONENT * math.log10(distance_m)
            power_dbm = TRANSMIT_POWER_DBM - lost_db
            received_dbm.append(power_dbm)
            covered += power_dbm >= RECEIVER_FLOOR_DBM
        return AlgorithmBenchmarkResult(
            algorithm_id=PLUGIN_ID,
            algorithm_version=PLUGIN_VERSION,
            provenance="registered",
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
            metrics={
                "covered_share": AlgorithmMetric(
                    value=covered / points if points else 0.0, origin="modelled"
                ),
                "mean_received_dbm": AlgorithmMetric(
                    value=sum(received_dbm) / points if points else 0.0, origin="modelled"
                ),
            },
            pipeline=(
                AlgorithmPipelineStep(
                    step_id="sample",
                    index=0,
                    label="Sample the ground",
                    input_sha256=sha256_canonical(inputs.model_dump(mode="json")),
                    output_sha256=sha256_canonical({"covered": covered, "points": points}),
                    elapsed_ms=0.0,
                ),
            ),
            params=dict(params),
            input=inputs,
        )
