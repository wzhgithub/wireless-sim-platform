"""The deterministic batched backend: observation matrices, fixed-weight MLP, array backends."""

from __future__ import annotations

import importlib.util

import numpy as np
import pytest

from wsim.contracts import SchemaValidationError, SemanticValidationError, SimViewSnapshot
from wsim.gpu_pool import DeterministicMlp, array_backend, stack_observations

OBSERVABLES = ("sinr_db", "interference_dbm", "packet_error_ratio")


def views(count: int, *, missing_every: int = 0) -> dict[str, SimViewSnapshot]:
    return {
        f"iface:n{index:03d}:rf0": SimViewSnapshot(
            sim_time_s=0.1,
            target_id=f"iface:n{index:03d}:rf0",
            node_metrics={}
            if missing_every and index % missing_every == 0
            else {
                "sinr_db": float(index),
                "interference_dbm": -100.0 + index / 7.0,
                "packet_error_ratio": index / (2.0 * count),
            },
        )
        for index in range(count)
    }


def test_stack_observations_builds_one_row_per_target_in_target_id_order() -> None:
    values, mask = stack_observations(views(4), OBSERVABLES)

    assert values.shape == mask.shape == (4, 3)
    assert values[:, 0].tolist() == [0.0, 1.0, 2.0, 3.0]
    assert mask.tolist() == [[1.0, 1.0, 1.0]] * 4


def test_an_observable_a_target_did_not_report_is_masked_not_zero_filled() -> None:
    values, mask = stack_observations(views(4, missing_every=2), OBSERVABLES)

    assert mask.tolist() == [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]
    assert values[0].tolist() == [0.0, 0.0, 0.0]  # the value of a masked cell carries no meaning
    assert values[1, 0] == 1.0


def test_stack_observations_needs_at_least_one_observable() -> None:
    with pytest.raises(SchemaValidationError, match="observable"):
        stack_observations(views(2), ())


def network(base_seed: int = 42, backend: str = "numpy") -> DeterministicMlp:
    return DeterministicMlp((3, 16, 4), base_seed=base_seed, stream_key="test/mlp", backend=backend)


def test_the_network_is_a_pure_function_of_its_seed_and_its_input() -> None:
    values, mask = stack_observations(views(64), OBSERVABLES)

    first = network()(values * mask)
    again = network()(values * mask)
    other = network(base_seed=43)(values * mask)

    assert first.shape == (64, 4)
    assert np.array_equal(first, again)
    assert not np.array_equal(first, other)
    assert np.isfinite(first).all()


def test_one_vectorised_pass_equals_evaluating_every_row_on_its_own() -> None:
    """No row's result depends on the other rows of its batch."""
    values, _ = stack_observations(views(256), OBSERVABLES)
    mlp = network()

    batched = mlp(values)
    for row in (0, 1, 37, 255):
        alone = mlp(values[row : row + 1])
        assert np.allclose(alone[0], batched[row], rtol=0.0, atol=1e-12)


def test_the_network_rejects_a_shape_without_an_input_and_an_output_layer() -> None:
    for sizes in ((3,), (0, 4), (3, 0), (3, 2, 0)):
        with pytest.raises(SchemaValidationError, match="layer_sizes"):
            DeterministicMlp(sizes, base_seed=1, stream_key="x")
    assert network().parameter_count == 3 * 16 + 16 * 4
    assert network().backend == "numpy"


def test_numpy_is_always_available_and_an_unknown_backend_is_refused() -> None:
    assert array_backend("numpy") is np
    with pytest.raises(SchemaValidationError, match="unknown array backend"):
        array_backend("tensorflow")


@pytest.mark.skipif(importlib.util.find_spec("cupy") is not None, reason="CuPy is installed")
def test_asking_for_cupy_without_cupy_is_an_error_never_a_silent_numpy_fallback() -> None:
    with pytest.raises(SemanticValidationError, match="not installed"):
        array_backend("cupy")


def test_detection_reports_numpy_when_no_optional_framework_is_installed() -> None:
    from wsim.gpu_pool import detect_compute_device

    device = detect_compute_device()
    torch_installed = importlib.util.find_spec("torch") is not None

    assert (device.backend == "numpy") is (not torch_installed)
    assert (device.cupy_version is not None) is (importlib.util.find_spec("cupy") is not None)
