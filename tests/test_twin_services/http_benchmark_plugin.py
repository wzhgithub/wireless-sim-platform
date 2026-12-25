"""An algorithm a research group might register: the smallest there is.

It is a module of the tests so that registering an algorithm over HTTP has a real class to load
from the entrypoint its manifest names.
"""

from __future__ import annotations

from typing import Any

from wsim.contracts import ConfidenceLevel, DeterministicRng
from wsim.contracts.twin import AlgorithmBenchmarkInput, AlgorithmBenchmarkResult, AlgorithmMetric


class HttpBenchmark:
    """Answers 42, and says it is an algorithm."""

    name = "The benchmark registered over HTTP"
    metric_names = ("answer",)

    def run_benchmark(
        self, inputs: AlgorithmBenchmarkInput, params: dict[str, Any], rng: DeterministicRng
    ) -> AlgorithmBenchmarkResult:
        del rng
        return AlgorithmBenchmarkResult(
            algorithm_id="tests.http_benchmark",
            algorithm_version="0.1.0",
            provenance="registered",
            metrics={"answer": AlgorithmMetric(value=42.0, origin="modelled")},
            params=dict(params),
            input=inputs,
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
        )
