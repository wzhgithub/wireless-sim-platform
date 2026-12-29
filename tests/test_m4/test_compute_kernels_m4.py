"""The M4 batch kernels (seam: ``wsim.compute.kernels``: ``link_budget_batch``,
``monte_carlo_sweep``, ``coverage_batch`` and ``doppler_matrix``).

Every kernel is checked against its formulas as a textbook states them, one link, one trial, one
grid point or one pair at a time in plain Python; the link budget also against the path loss and
the thermal noise of the reference engine. Each test is named for the property it holds: the state
a result is in, how the result follows from the arguments, what is refused, what always holds of a
result, and what repeats to the bit.

Nothing here depends on the machine. Where a number is judged, the kernel names the NumPy compute
backend, so a host with a GPU runs the same assertions. PyTorch is imported by one parity test
alone, which skips where it is not installed; the stand-ins for it only show the kernels refusing
a compute backend that is not there.
"""

from __future__ import annotations

import dataclasses
import math
import numbers
import sys
import warnings
from collections.abc import Callable, Mapping, Sequence
from types import ModuleType
from typing import Any, cast

import numpy as np
import numpy.typing as npt
import pytest

import wsim.compute.kernels.coverage_batch as coverage_module
import wsim.compute.kernels.doppler_matrix as doppler_module
import wsim.compute.kernels.link_budget_batch as link_module
import wsim.compute.kernels.monte_carlo_sweep as sweep_module
from wsim.compute import ComputeBackend, ComputeBackendKind
from wsim.compute.kernels.coverage_batch import CoverageBatchResult, compute_coverage_batch
from wsim.compute.kernels.doppler_matrix import DopplerMatrixResult, compute_doppler_matrix
from wsim.compute.kernels.link_budget_batch import (
    THERMAL_NOISE_DENSITY_DBM_HZ,
    LinkBudgetBatchResult,
    compute_link_budget_batch,
)
from wsim.compute.kernels.monte_carlo_sweep import (
    MonteCarloSweepResult,
    run_monte_carlo_sweep,
)
from wsim.contracts import EnvironmentSpec
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.engine_ref.physics import (
    SPEED_OF_LIGHT_MPS,
    free_space_path_loss_db,
    log_distance_path_loss_db,
    noise_power_dbm,
    noise_psd_dbm_hz,
)

Result = LinkBudgetBatchResult | MonteCarloSweepResult | CoverageBatchResult | DopplerMatrixResult

#: One array of a result, as a test compares it.
Array = npt.NDArray[Any]

#: What a result may differ from a formula by: a share of its size and an absolute amount, both
#: far below a thousandth of a decibel.
TOLERANCE = 1e-12


# -- How the tests look at a result ----------------------------------------------------------------


def backend_of(kind: ComputeBackendKind, device: str = "cpu") -> ComputeBackend:
    """A compute backend named by the test, whatever the host would resolve to."""
    return ComputeBackend(
        backend_kind=kind,
        device=device,
        gpu_model=None,
        cuda_version=None,
        torch_version=None,
        numpy_version=np.__version__,
        fallback_reason=None if kind == "cuda" else "named by the test",
        deterministic_flags={},
        cache_tag=f"{kind}:test",
    )


def fields_of(result: Result) -> dict[str, Array]:
    """Every array a result holds, by the name of its field, as the kernel made it."""
    fields = dataclasses.fields(cast("Any", result))
    return {field.name: getattr(result, field.name) for field in fields}


def arrays_of(result: Result) -> dict[str, Array]:
    """Every value of a result as a float64 array, a scalar included, for two results to compare."""
    return {name: np.asarray(array, dtype=np.float64) for name, array in fields_of(result).items()}


def assert_held(result: Result, shape: tuple[int, ...], *, integer: str | None = None) -> None:
    """A result is frozen and holds read-only arrays of ``shape``, float64, and one int64."""
    for name, array in fields_of(result).items():
        assert array.shape == shape, name
        assert array.dtype == (np.int64 if name == integer else np.float64), name
        assert not array.flags.writeable, name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(result, next(iter(fields_of(result))), None)


def assert_close(actual: Array, expected: Array, *, what: str) -> None:
    """``actual`` lies within the tolerance of ``expected``, relative to its size and absolute."""
    np.testing.assert_allclose(actual, expected, rtol=TOLERANCE, atol=TOLERANCE, err_msg=what)


def assert_same(actual: Array, expected: Array, *, what: str) -> None:
    """``actual`` and ``expected`` hold the same numbers to the bit."""
    np.testing.assert_array_equal(actual, expected, err_msg=what)


def refusal(call: Callable[[], object]) -> SchemaValidationError:
    """Runs ``call`` and gives the ``SchemaValidationError`` it raised: a 400, and no other."""
    with pytest.raises(SchemaValidationError) as caught:
        call()
    assert caught.value.http_status == 400
    assert caught.value.error_code == "SCHEMA_VALIDATION_ERROR"
    return caught.value


def replaced(
    kernels: Mapping[str, Callable[[npt.ArrayLike], object]], field: str, value: object
) -> SchemaValidationError:
    """Calls the kernel behind ``field`` with ``value`` in the place of that argument."""
    call = kernels[field]
    return refusal(lambda: call(cast("npt.ArrayLike", value)))


# -- The link budget -------------------------------------------------------------------------------


#: Three links, 100, 200 and 300 metres long, at 3.5 GHz, unless a test replaces an argument.
LINKS = (100.0, 200.0, 300.0)


def link(
    *,
    distance_m: npt.ArrayLike = LINKS,
    freq_hz: npt.ArrayLike = 3.5e9,
    tx_power_dbm: npt.ArrayLike = 23.0,
    tx_gain_db: npt.ArrayLike = 0.0,
    rx_gain_db: npt.ArrayLike = 0.0,
    bandwidth_hz: npt.ArrayLike = 20e6,
    noise_figure_db: npt.ArrayLike = 5.0,
    extra_loss_db: npt.ArrayLike = 0.0,
    interference_dbm: npt.ArrayLike | None = None,
    exponent: npt.ArrayLike = 2.0,
    reference_distance_m: npt.ArrayLike = 1.0,
    compute_backend: str | None = "numpy",
) -> LinkBudgetBatchResult:
    """The link budget on NumPy, with the arguments a test gives and defaults for the rest."""
    return compute_link_budget_batch(
        distance_m,
        freq_hz,
        tx_power_dbm,
        tx_gain_db=tx_gain_db,
        rx_gain_db=rx_gain_db,
        bandwidth_hz=bandwidth_hz,
        noise_figure_db=noise_figure_db,
        extra_loss_db=extra_loss_db,
        interference_dbm=interference_dbm,
        exponent=exponent,
        reference_distance_m=reference_distance_m,
        compute_backend=compute_backend,
    )


def scalar_link(
    distance_m: float,
    freq_hz: float,
    tx_power_dbm: float,
    *,
    tx_gain_db: float = 0.0,
    rx_gain_db: float = 0.0,
    bandwidth_hz: float = 20e6,
    noise_figure_db: float = 5.0,
    extra_loss_db: float = 0.0,
    interference_dbm: float | None = None,
    exponent: float = 2.0,
    reference_distance_m: float = 1.0,
) -> dict[str, float]:
    """The budget of one link as a textbook states it, in plain Python.

    The ratio against noise and interference adds the two as powers, as the textbook writes it and
    without the care against overflow that the kernel takes.
    """
    fspl_db = 20.0 * math.log10(4.0 * math.pi * reference_distance_m * freq_hz / SPEED_OF_LIGHT_MPS)
    path_loss_db = (
        fspl_db
        + 10.0 * exponent * math.log10(max(distance_m, reference_distance_m) / reference_distance_m)
        + extra_loss_db
    )
    rx_power_dbm = tx_power_dbm + tx_gain_db + rx_gain_db - path_loss_db
    noise_power_dbm = -174.0 + 10.0 * math.log10(bandwidth_hz) + noise_figure_db
    snr_db = rx_power_dbm - noise_power_dbm
    sinr_db = snr_db
    if interference_dbm is not None:
        noise_and_interference = 10.0 ** (noise_power_dbm / 10.0) + 10.0 ** (
            interference_dbm / 10.0
        )
        sinr_db = rx_power_dbm - 10.0 * math.log10(noise_and_interference)
    return {
        "fspl_db": fspl_db,
        "path_loss_db": path_loss_db,
        "rx_power_dbm": rx_power_dbm,
        "noise_power_dbm": noise_power_dbm,
        "snr_db": snr_db,
        "sinr_db": sinr_db,
    }


#: How a test puts one argument in the place of another.
LINK: dict[str, Callable[[npt.ArrayLike], object]] = {
    "distance_m": lambda value: link(distance_m=value),
    "freq_hz": lambda value: link(freq_hz=value),
    "tx_power_dbm": lambda value: link(tx_power_dbm=value),
    "tx_gain_db": lambda value: link(tx_gain_db=value),
    "rx_gain_db": lambda value: link(rx_gain_db=value),
    "bandwidth_hz": lambda value: link(bandwidth_hz=value),
    "noise_figure_db": lambda value: link(noise_figure_db=value),
    "extra_loss_db": lambda value: link(extra_loss_db=value),
    "interference_dbm": lambda value: link(interference_dbm=value),
    "exponent": lambda value: link(exponent=value),
    "reference_distance_m": lambda value: link(reference_distance_m=value),
}

#: An argument no sound link budget carries: what it was given, and the reason it is refused.
LINK_REFUSALS: list[tuple[str, object, str]] = [
    ("distance_m", 0.0, "invalid_distance"),
    ("distance_m", -1.0, "invalid_distance"),
    ("distance_m", [100.0, 0.0, 300.0], "invalid_distance"),
    ("distance_m", math.nan, "non_finite"),
    ("distance_m", -math.inf, "non_finite"),
    ("distance_m", [100.0, math.inf, 300.0], "non_finite"),
    ("freq_hz", math.nan, "non_finite"),
    ("freq_hz", math.inf, "non_finite"),
    ("bandwidth_hz", 0.0, "invalid_bandwidth"),
    ("bandwidth_hz", -20e6, "invalid_bandwidth"),
    ("bandwidth_hz", -math.inf, "non_finite"),
    ("reference_distance_m", 0.0, "invalid_reference_distance"),
    ("reference_distance_m", -1.0, "invalid_reference_distance"),
    ("reference_distance_m", math.nan, "non_finite"),
    ("exponent", 0.999, "invalid_exponent"),
    ("exponent", 0.5, "invalid_exponent"),
    ("exponent", -2.0, "invalid_exponent"),
    ("exponent", math.nan, "non_finite"),
    ("exponent", math.inf, "non_finite"),
    ("tx_power_dbm", math.nan, "non_finite"),
    ("tx_power_dbm", [23.0, -math.inf, 23.0], "non_finite"),
    ("tx_gain_db", math.inf, "non_finite"),
    ("rx_gain_db", -math.inf, "non_finite"),
    ("noise_figure_db", math.nan, "non_finite"),
    ("extra_loss_db", math.inf, "non_finite"),
    ("interference_dbm", math.nan, "non_finite"),
    ("interference_dbm", [-80.0, math.inf, -90.0], "non_finite"),
    ("tx_power_dbm", True, "not_a_number"),
    ("freq_hz", True, "not_a_number"),
    ("bandwidth_hz", False, "not_a_number"),
    ("noise_figure_db", np.bool_(True), "not_a_number"),
    ("exponent", np.bool_(True), "not_a_number"),
    ("reference_distance_m", True, "not_a_number"),
    ("interference_dbm", True, "not_a_number"),
    ("distance_m", [True, False, True], "not_a_number"),
    ("tx_power_dbm", [23.0, True, 23.0], "not_a_number"),
    ("freq_hz", (3.5e9, np.bool_(False)), "not_a_number"),
    ("tx_gain_db", [True, False, True], "not_a_number"),
    ("distance_m", "near", "not_a_number"),
    ("distance_m", ["100", "200", "300"], "not_a_number"),
    ("tx_power_dbm", "23.0", "not_a_number"),
    ("freq_hz", 3.5e9 + 0j, "not_a_number"),
    ("distance_m", [100.0, None, 300.0], "not_a_number"),
    ("distance_m", [[100.0, 200.0, 300.0]], "invalid_shape"),
    ("tx_power_dbm", np.zeros((3, 1)), "invalid_shape"),
    ("freq_hz", [3.5e9, 2.4e9], "invalid_shape"),
    ("tx_power_dbm", [23.0], "invalid_shape"),
    ("extra_loss_db", [0.0, 1.0, 2.0, 3.0], "invalid_shape"),
    ("interference_dbm", [-80.0], "invalid_shape"),
    ("exponent", [[2.0, 2.0, 2.0]], "invalid_shape"),
]


def test_state_the_budget_is_six_read_only_float64_arrays_of_one_entry_per_link() -> None:
    result = link()
    assert isinstance(result, LinkBudgetBatchResult)
    assert tuple(fields_of(result)) == (
        "fspl_db",
        "path_loss_db",
        "rx_power_dbm",
        "noise_power_dbm",
        "snr_db",
        "sinr_db",
    )
    assert_held(result, (3,))


def test_transitions_with_every_argument_given_per_link_each_link_is_the_textbook_s() -> None:
    rng = np.random.default_rng(11)
    count = 64
    given: dict[str, Array] = {
        name: np.asarray(rng.uniform(low, high, count), dtype=np.float64)
        for name, low, high in (
            ("distance_m", 0.5, 5e3),
            ("freq_hz", 700e6, 28e9),
            ("tx_power_dbm", -10.0, 46.0),
            ("tx_gain_db", 0.0, 30.0),
            ("rx_gain_db", 0.0, 20.0),
            ("bandwidth_hz", 1e6, 100e6),
            ("noise_figure_db", 0.0, 12.0),
            ("extra_loss_db", 0.0, 30.0),
            ("interference_dbm", -130.0, -60.0),
            ("exponent", 1.0, 5.0),
            ("reference_distance_m", 0.1, 100.0),
        )
    }
    # The cast tells the type checker what the dictionary holds: one array per argument of the
    # link, and nothing for the helper's own ``compute_backend``.
    result = link(**cast("dict[str, Any]", given))
    budgets = [
        scalar_link(**{name: float(values[index]) for name, values in given.items()})
        for index in range(count)
    ]
    for name in budgets[0]:
        expected = np.asarray([budget[name] for budget in budgets], dtype=np.float64)
        assert_close(getattr(result, name), expected, what=name)


def test_transitions_the_free_space_loss_and_the_path_loss_are_the_engine_s_own() -> None:
    distances = np.asarray([0.5, 1.0, 37.5, 4e3])
    frequencies = np.asarray([700e6, 3.5e9, 28e9, 3.5e9])
    result = link(distance_m=distances, freq_hz=frequencies)
    assert_same(result.fspl_db, free_space_path_loss_db(1.0, frequencies), what="fspl_db")
    expected = log_distance_path_loss_db(
        distances, frequencies, exponent=2.0, reference_distance_m=1.0, reference_loss_db=None
    )
    assert_same(result.path_loss_db, expected, what="path_loss_db")
    # Another reference distance moves the free-space loss by what the distance ratio says.
    ten_metres = link(distance_m=distances, freq_hz=frequencies, reference_distance_m=10.0)
    assert_same(ten_metres.fspl_db, free_space_path_loss_db(10.0, frequencies), what="fspl_db")
    assert ten_metres.fspl_db[0] == pytest.approx(result.fspl_db[0] + 20.0, rel=0.0, abs=TOLERANCE)


def test_transitions_the_noise_is_the_thermal_noise_of_the_band() -> None:
    bandwidths = np.asarray([1.0, 20e6, 100e6])
    figures = np.asarray([0.0, 5.0, 9.0])
    result = link(bandwidth_hz=bandwidths, noise_figure_db=figures)
    # The density the platform assumes, ten times the logarithm of the bandwidth, and the figure.
    assert result.noise_power_dbm[0] == -174.0
    assert_same(
        result.noise_power_dbm,
        -174.0 + 10.0 * np.log10(bandwidths) + figures,
        what="noise_power_dbm",
    )
    expected = [
        noise_power_dbm(noise_psd_dbm_hz(-174.0, figure), bandwidth)
        for bandwidth, figure in zip(bandwidths.tolist(), figures.tolist(), strict=True)
    ]
    assert_close(result.noise_power_dbm, np.asarray(expected), what="the engine's thermal noise")
    assert result.noise_power_dbm[1] == pytest.approx(-95.99, abs=1e-2)


def test_transitions_the_noise_starts_where_the_platform_s_defaults_start() -> None:
    fields = EnvironmentSpec.model_fields
    assert fields["ambient_psd_dbm_hz"].default == THERMAL_NOISE_DENSITY_DBM_HZ
    assert link().noise_power_dbm[0] == pytest.approx(
        noise_power_dbm(noise_psd_dbm_hz(-174.0, fields["noise_figure_db"].default), 20e6),
        rel=0.0,
        abs=TOLERANCE,
    )


def test_transitions_the_loss_stands_still_within_the_reference_distance_then_grows() -> None:
    result = link(distance_m=[0.5, 1.0, 10.0, 100.0, 1000.0])
    # A link shorter than the reference distance loses what a link of that distance loses.
    assert result.path_loss_db[0] == result.path_loss_db[1] == result.fspl_db[0]
    for near, far in ((1, 2), (2, 3), (3, 4)):
        # Ten times as far costs 10·n decibels more: 20 dB while the exponent is 2.
        difference = result.path_loss_db[far] - result.path_loss_db[near]
        assert difference == pytest.approx(20.0, rel=0.0, abs=TOLERANCE)
    steep = link(distance_m=[1.0, 10.0], exponent=4.0)
    assert steep.path_loss_db[1] - steep.path_loss_db[0] == pytest.approx(40.0, abs=TOLERANCE)


def test_transitions_without_interference_the_sinr_is_the_snr_and_interference_lowers_it() -> None:
    quiet = link()
    assert_same(quiet.sinr_db, quiet.snr_db, what="sinr_db without interference")
    loud = link(interference_dbm=[-80.0, -95.0, -110.0])
    assert_same(loud.snr_db, quiet.snr_db, what="snr_db")
    assert (loud.sinr_db < loud.snr_db).all()
    noise_dbm = float(quiet.noise_power_dbm[0])
    # An interferer as strong as the noise takes 10·log10(2) decibels off the ratio.
    halved = link(interference_dbm=noise_dbm)
    lost = 10.0 * math.log10(2.0)
    assert halved.sinr_db[0] == pytest.approx(halved.snr_db[0] - lost, rel=0.0, abs=TOLERANCE)
    # An interferer 400 decibels under the noise is under what a float64 can add to the noise.
    faint = link(interference_dbm=noise_dbm - 400.0)
    assert_same(faint.sinr_db, quiet.sinr_db, what="sinr_db beside a faint interferer")


def test_transitions_a_number_stands_for_every_link_and_links_need_no_arrays() -> None:
    spelled_out = link(freq_hz=[3.5e9, 3.5e9, 3.5e9], tx_power_dbm=np.full(3, 23.0))
    assert_same(link().sinr_db, spelled_out.sinr_db, what="sinr_db")
    one = link(distance_m=100.0, freq_hz=3.5e9, tx_power_dbm=23.0)
    assert one.snr_db.shape == (1,)
    assert one.snr_db[0] == link().snr_db[0]


@pytest.mark.parametrize("frequency", [0.0, -3.5e9])
def test_refusal_a_frequency_of_zero_or_less_is_refused(frequency: float) -> None:
    """The proof that the frequency guard is needed: without it nothing else refuses these."""
    with pytest.raises(SchemaValidationError) as caught:
        compute_link_budget_batch([100.0, 200.0], frequency, 23.0)
    assert caught.value.http_status == 400
    assert caught.value.details == {"reason": "invalid_frequency"}
    assert "freq_hz" in caught.value.message


@pytest.mark.parametrize(("field", "value", "reason"), LINK_REFUSALS)
def test_refusal_what_is_not_a_sound_link_budget_is_refused(
    field: str, value: object, reason: str
) -> None:
    assert replaced(LINK, field, value).details["reason"] == reason


def test_postconditions_an_exponent_of_one_is_a_model_and_may_be_given_per_link() -> None:
    result = link(exponent=[1.0, 2.0, 3.5])
    for index, exponent in enumerate((1.0, 2.0, 3.5)):
        expected = scalar_link(LINKS[index], 3.5e9, 23.0, exponent=exponent)
        assert result.path_loss_db[index] == pytest.approx(
            expected["path_loss_db"], rel=0.0, abs=TOLERANCE
        )


def test_postconditions_a_batch_of_no_links_gives_empty_arrays() -> None:
    result = link(distance_m=[])
    assert all(array.shape == (0,) for array in arrays_of(result).values())


def test_postconditions_an_interference_too_strong_for_its_linear_power_stays_finite() -> None:
    result = link(interference_dbm=1e300)
    assert np.isfinite(result.sinr_db).all()
    # The interference stands so far above the noise that the ratio is the signal less it.
    assert_same(result.sinr_db, result.rx_power_dbm - 1e300, what="sinr_db")


def test_invariant_the_same_links_give_the_same_budget_to_the_bit() -> None:
    first, second = link(interference_dbm=-90.0), link(interference_dbm=-90.0)
    for name, array in arrays_of(first).items():
        assert_same(array, arrays_of(second)[name], what=name)
    assert first.sinr_db is not second.sinr_db


def test_refusal_a_refused_budget_leaves_the_caller_s_arrays_as_they_were() -> None:
    distances = np.asarray(LINKS)
    powers = np.full(3, 23.0)
    distances_before, powers_before = distances.copy(), powers.copy()
    link(distance_m=distances, tx_power_dbm=powers)
    refusal(lambda: link(distance_m=distances, freq_hz=[3.5e9, 0.0, 3.5e9]))
    assert_same(distances, distances_before, what="distance_m")
    assert_same(powers, powers_before, what="tx_power_dbm")


def test_state_sound_links_are_computed_without_a_warning() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        link(interference_dbm=-300.0)
        link(interference_dbm=1e300)
        link(distance_m=[])


# -- The Monte Carlo sweep -------------------------------------------------------------------------


def sweep(
    *,
    mean_sinr_db: npt.ArrayLike = 10.0,
    shadowing_std_db: npt.ArrayLike = 6.0,
    num_trials: object = 1024,
    outage_threshold_db: npt.ArrayLike = 0.0,
    seed: object = 42,
    compute_backend: str | None = "numpy",
) -> MonteCarloSweepResult:
    """A sweep of 1024 trials on NumPy, with the arguments a test gives and defaults elsewhere."""
    return run_monte_carlo_sweep(
        mean_sinr_db,
        shadowing_std_db,
        num_trials=cast("int", num_trials),
        outage_threshold_db=outage_threshold_db,
        seed=cast("int", seed),
        compute_backend=compute_backend,
    )


#: How a test puts one argument in the place of another.
SWEEP: dict[str, Callable[[npt.ArrayLike], object]] = {
    "mean_sinr_db": lambda value: sweep(mean_sinr_db=value),
    "shadowing_std_db": lambda value: sweep(shadowing_std_db=value),
    "num_trials": lambda value: sweep(num_trials=value),
    "outage_threshold_db": lambda value: sweep(outage_threshold_db=value),
    "seed": lambda value: sweep(seed=value),
}

#: An argument no sound sweep carries: what it was given, and the reason it is refused.
SWEEP_REFUSALS: list[tuple[str, object, str]] = [
    ("num_trials", 0, "invalid_num_trials"),
    ("num_trials", -5, "invalid_num_trials"),
    ("num_trials", 200_001, "invalid_num_trials"),
    ("num_trials", True, "invalid_num_trials"),
    ("num_trials", np.bool_(False), "invalid_num_trials"),
    ("num_trials", 1024.0, "invalid_num_trials"),
    ("num_trials", "1024", "invalid_num_trials"),
    ("num_trials", None, "invalid_num_trials"),
    ("shadowing_std_db", -0.5, "invalid_shadowing_std"),
    ("shadowing_std_db", -8.0, "invalid_shadowing_std"),
    ("shadowing_std_db", math.nan, "non_finite"),
    ("shadowing_std_db", math.inf, "non_finite"),
    ("shadowing_std_db", True, "not_a_number"),
    ("shadowing_std_db", "6", "not_a_number"),
    ("mean_sinr_db", math.nan, "non_finite"),
    ("mean_sinr_db", -math.inf, "non_finite"),
    ("mean_sinr_db", False, "not_a_number"),
    ("mean_sinr_db", "10", "not_a_number"),
    ("mean_sinr_db", [10.0], "invalid_shape"),
    ("outage_threshold_db", math.inf, "non_finite"),
    ("outage_threshold_db", math.nan, "non_finite"),
    ("outage_threshold_db", True, "not_a_number"),
    ("seed", True, "invalid_seed"),
    ("seed", np.bool_(False), "invalid_seed"),
    ("seed", -1, "invalid_seed"),
    ("seed", 42.0, "invalid_seed"),
    ("seed", "42", "invalid_seed"),
    ("seed", None, "invalid_seed"),
]


def test_state_the_sweep_is_a_read_only_float64_sample_and_five_floats() -> None:
    result = sweep(num_trials=512)
    assert isinstance(result, MonteCarloSweepResult)
    assert tuple(fields_of(result)) == (
        "sample_sinr_db",
        "mean_sinr_db",
        "p05_sinr_db",
        "p50_sinr_db",
        "p95_sinr_db",
        "outage_probability",
    )
    assert type(result.sample_sinr_db) is np.ndarray
    assert result.sample_sinr_db.dtype == np.float64
    assert not result.sample_sinr_db.flags.writeable
    for name in ("mean_sinr_db", "p05_sinr_db", "p50_sinr_db", "p95_sinr_db", "outage_probability"):
        assert type(getattr(result, name)) is float, name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(result, next(iter(fields_of(result))), 0.0)


def test_transitions_the_trials_are_the_seeded_generator_s_draws_above_the_mean() -> None:
    result = sweep(mean_sinr_db=4.0, shadowing_std_db=8.0, num_trials=4096, seed=7)
    draws = np.asarray(np.random.default_rng(7).standard_normal(4096), dtype=np.float64)
    assert_same(result.sample_sinr_db, 4.0 + 8.0 * draws, what="sample_sinr_db")


def test_transitions_the_statistics_are_taken_over_the_trials() -> None:
    result = sweep(num_trials=5000, seed=3)
    samples = result.sample_sinr_db
    assert result.mean_sinr_db == float(np.mean(samples))
    for name, percent in (("p05_sinr_db", 5.0), ("p50_sinr_db", 50.0), ("p95_sinr_db", 95.0)):
        assert getattr(result, name) == float(np.percentile(samples, percent))
    # A trial below the threshold is an outage, and the outage is the share of such trials.
    assert result.outage_probability == np.count_nonzero(samples < 0.0) / 5000
    below = sweep(num_trials=5000, seed=3, outage_threshold_db=-50.0)
    assert below.outage_probability == np.count_nonzero(samples < -50.0) / 5000


def test_transitions_without_shadowing_every_trial_is_the_mean() -> None:
    result = sweep(shadowing_std_db=0.0, num_trials=16, outage_threshold_db=10.0)
    assert_same(result.sample_sinr_db, np.full(16, 10.0), what="sample_sinr_db")
    for name in ("mean_sinr_db", "p05_sinr_db", "p50_sinr_db", "p95_sinr_db"):
        assert getattr(result, name) == 10.0, name
    assert result.outage_probability == 0.0
    under = sweep(shadowing_std_db=0.0, num_trials=16, outage_threshold_db=10.000001)
    assert under.outage_probability == 1.0


@pytest.mark.parametrize("trials", [1, 2, 3, 17, 1024])
@pytest.mark.parametrize("seed", [0, 1, 2, 3, 5, 8])
def test_postconditions_the_quantiles_are_ordered_and_the_outage_is_a_share(
    trials: int, seed: int
) -> None:
    result = sweep(num_trials=trials, seed=seed)
    samples = result.sample_sinr_db
    assert samples.min() <= result.p05_sinr_db <= result.p50_sinr_db <= result.p95_sinr_db
    assert result.p95_sinr_db <= samples.max()
    assert 0.0 <= result.outage_probability <= 1.0
    assert result.outage_probability == np.count_nonzero(samples < 0.0) / trials


def test_postconditions_a_large_sweep_has_the_shape_of_its_shadowing() -> None:
    result = sweep(
        mean_sinr_db=10.0,
        shadowing_std_db=8.0,
        num_trials=200_000,
        outage_threshold_db=10.0,
        seed=1,
    )
    # Half of the trials lie under the mean, and one in twenty lies 1.645 deviations above it.
    assert result.outage_probability == pytest.approx(0.5, abs=0.01)
    assert result.mean_sinr_db == pytest.approx(10.0, abs=0.05)
    assert result.p50_sinr_db == pytest.approx(10.0, abs=0.05)
    assert result.p95_sinr_db == pytest.approx(10.0 + 8.0 * 1.6448536269514722, abs=0.05)


@pytest.mark.parametrize(("field", "value", "reason"), SWEEP_REFUSALS)
def test_refusal_what_is_not_a_sound_sweep_is_refused(
    field: str, value: object, reason: str
) -> None:
    assert replaced(SWEEP, field, value).details["reason"] == reason


def test_refusal_the_number_of_trials_may_be_one_or_the_most_allowed() -> None:
    assert sweep(num_trials=1).sample_sinr_db.shape == (1,)
    assert sweep(num_trials=200_000).sample_sinr_db.shape == (200_000,)
    assert sweep(shadowing_std_db=0.0, num_trials=2).sample_sinr_db.shape == (2,)


def test_invariant_a_seed_isolates_its_draws_and_the_global_stream_is_never_used() -> None:
    first, again, other = sweep(seed=9), sweep(seed=9), sweep(seed=10)
    for name, value in arrays_of(first).items():
        assert_same(value, arrays_of(again)[name], what=name)
    assert not np.array_equal(other.sample_sinr_db, first.sample_sinr_db)
    before = np.random.get_state()
    sweep(seed=11)
    after = np.random.get_state()
    assert after[2] == before[2]
    assert_same(after[1], before[1], what="the key of the global stream")


def test_invariant_a_seed_may_be_zero_as_large_as_it_likes_or_a_numpy_integer() -> None:
    assert_same(sweep(seed=np.int64(42)).sample_sinr_db, sweep(seed=42).sample_sinr_db, what="seed")
    assert sweep(seed=0).sample_sinr_db.shape == (1024,)
    assert not np.array_equal(
        sweep(seed=2**64).sample_sinr_db, sweep(seed=2**64 + 1).sample_sinr_db
    )


# -- The coverage ----------------------------------------------------------------------------------


#: Four points of a grid, each given by its ``x`` and ``y`` in metres.
GRID: tuple[tuple[float, float], ...] = ((0.0, 0.0), (30.0, 0.0), (60.0, 0.0), (0.0, 40.0))
#: Four stations that stand in and around the grid, each at ``(x, y, z)`` in metres.
STATIONS: tuple[tuple[float, float, float], ...] = (
    (0.0, 0.0, 30.0),
    (60.0, 0.0, 10.0),
    (0.0, 40.0, 25.0),
    (100.0, 100.0, 20.0),
)


def coverage(
    *,
    grid_xy_m: npt.ArrayLike = GRID,
    station_pos_m: npt.ArrayLike = STATIONS,
    station_tx_power_dbm: npt.ArrayLike = 23.0,
    station_freq_hz: npt.ArrayLike = 3.5e9,
    station_tx_gain_db: npt.ArrayLike | None = None,
    grid_height_m: npt.ArrayLike = 1.5,
    exponent: npt.ArrayLike = 3.0,
    bandwidth_hz: npt.ArrayLike = 20e6,
    noise_figure_db: npt.ArrayLike = 5.0,
    compute_backend: str | None = "numpy",
) -> CoverageBatchResult:
    """The coverage of the grid by the four stations on NumPy, with the arguments a test gives."""
    return compute_coverage_batch(
        grid_xy_m,
        station_pos_m,
        station_tx_power_dbm,
        station_freq_hz,
        station_tx_gain_db=station_tx_gain_db,
        grid_height_m=grid_height_m,
        exponent=exponent,
        bandwidth_hz=bandwidth_hz,
        noise_figure_db=noise_figure_db,
        compute_backend=compute_backend,
    )


def scalar_coverage(
    grid: Sequence[Sequence[float]],
    stations: Sequence[Sequence[float]],
    *,
    powers: Sequence[float],
    frequencies: Sequence[float],
    gains: Sequence[float],
    height: float = 1.5,
    exponent: float = 3.0,
    bandwidth_hz: float = 20e6,
    noise_figure_db: float = 5.0,
) -> dict[str, list[float]]:
    """The coverage of a grid as a textbook states it, one point and one station at a time.

    An interferer is heard with the share of its band that lies inside the served band, and its
    power is added to the noise as a power, without the care against overflow the kernel takes.
    """
    noise_dbm = -174.0 + 10.0 * math.log10(bandwidth_hz) + noise_figure_db
    best_rsrp_dbm: list[float] = []
    best_server_index: list[float] = []
    sinr_db: list[float] = []
    for x, y in grid:
        received_dbm, low_hz, high_hz = [], [], []
        for station, (sx, sy, sz) in enumerate(stations):
            distance = max(math.sqrt((sx - x) ** 2 + (sy - y) ** 2 + (sz - height) ** 2), 1.0)
            loss_db = 20.0 * math.log10(4.0 * math.pi * frequencies[station] / SPEED_OF_LIGHT_MPS)
            loss_db += 10.0 * exponent * math.log10(distance)
            received_dbm.append(powers[station] + gains[station] - loss_db)
            low_hz.append(frequencies[station] - bandwidth_hz / 2.0)
            high_hz.append(frequencies[station] + bandwidth_hz / 2.0)
        server = max(range(len(stations)), key=lambda other: (received_dbm[other], -other))
        interference_mw = 0.0
        for other in range(len(stations)):
            overlap_hz = min(high_hz[server], high_hz[other]) - max(low_hz[server], low_hz[other])
            if other != server and overlap_hz > 0.0:
                interference_mw += 10.0 ** (received_dbm[other] / 10.0) * overlap_hz / bandwidth_hz
        noise_and_interference_mw = 10.0 ** (noise_dbm / 10.0) + interference_mw
        best_rsrp_dbm.append(received_dbm[server])
        best_server_index.append(float(server))
        sinr_db.append(received_dbm[server] - 10.0 * math.log10(noise_and_interference_mw))
    return {
        "best_rsrp_dbm": best_rsrp_dbm,
        "best_server_index": best_server_index,
        "sinr_db": sinr_db,
    }


#: How a test puts one argument in the place of another.
COVERAGE: dict[str, Callable[[npt.ArrayLike], object]] = {
    "grid_xy_m": lambda value: coverage(grid_xy_m=value),
    "station_pos_m": lambda value: coverage(station_pos_m=value),
    "station_tx_power_dbm": lambda value: coverage(station_tx_power_dbm=value),
    "station_freq_hz": lambda value: coverage(station_freq_hz=value),
    "station_tx_gain_db": lambda value: coverage(station_tx_gain_db=value),
    "grid_height_m": lambda value: coverage(grid_height_m=value),
    "exponent": lambda value: coverage(exponent=value),
    "bandwidth_hz": lambda value: coverage(bandwidth_hz=value),
    "noise_figure_db": lambda value: coverage(noise_figure_db=value),
}

#: An argument no sound coverage carries: what it was given, and the reason it is refused.
COVERAGE_REFUSALS: list[tuple[str, object, str]] = [
    ("grid_xy_m", ((0.0, 0.0, 0.0),), "invalid_shape"),
    ("grid_xy_m", (0.0, 0.0, 30.0, 0.0), "invalid_shape"),
    ("grid_xy_m", ((0.0,), (30.0,)), "invalid_shape"),
    ("grid_xy_m", 0.0, "invalid_shape"),
    ("grid_xy_m", ((0.0, math.nan),), "non_finite"),
    ("grid_xy_m", ((0.0, math.inf),), "non_finite"),
    ("grid_xy_m", ((True, False),), "not_a_number"),
    ("grid_xy_m", (("0.0", "30.0"),), "not_a_number"),
    ("station_pos_m", ((0.0, 0.0), (60.0, 0.0)), "invalid_shape"),
    ("station_pos_m", np.zeros((4, 3, 1)), "invalid_shape"),
    ("station_pos_m", 0.0, "invalid_shape"),
    ("station_pos_m", ((0.0, 0.0, math.nan),), "non_finite"),
    ("station_pos_m", ((0.0, 0.0, -math.inf),), "non_finite"),
    ("station_pos_m", ((True, False, False), (True, False, False)), "not_a_number"),
    ("station_tx_power_dbm", (23.0,), "invalid_shape"),
    ("station_tx_power_dbm", (23.0, 23.0, 23.0), "invalid_shape"),
    ("station_tx_power_dbm", ((23.0, 23.0, 23.0, 23.0),), "invalid_shape"),
    ("station_tx_power_dbm", math.nan, "non_finite"),
    ("station_tx_power_dbm", (23.0, math.inf, 23.0, 23.0), "non_finite"),
    ("station_tx_power_dbm", True, "not_a_number"),
    ("station_tx_power_dbm", (23.0, 23.0, "23.0", 23.0), "not_a_number"),
    ("station_freq_hz", 0.0, "invalid_frequency"),
    ("station_freq_hz", -3.5e9, "invalid_frequency"),
    ("station_freq_hz", (3.5e9, 3.5e9, 0.0, 3.5e9), "invalid_frequency"),
    ("station_freq_hz", math.nan, "non_finite"),
    ("station_freq_hz", math.inf, "non_finite"),
    ("station_freq_hz", False, "not_a_number"),
    ("station_freq_hz", (3.5e9,), "invalid_shape"),
    ("station_tx_gain_db", (0.0, 0.0), "invalid_shape"),
    ("station_tx_gain_db", math.nan, "non_finite"),
    ("station_tx_gain_db", True, "not_a_number"),
    ("station_tx_gain_db", (0.0, 0.0, 0.0, math.inf), "non_finite"),
    ("grid_height_m", math.nan, "non_finite"),
    ("grid_height_m", math.inf, "non_finite"),
    ("grid_height_m", True, "not_a_number"),
    ("grid_height_m", (1.5,), "invalid_shape"),
    ("exponent", 0.999, "invalid_exponent"),
    ("exponent", 0.5, "invalid_exponent"),
    ("exponent", -3.0, "invalid_exponent"),
    ("exponent", math.nan, "non_finite"),
    ("exponent", math.inf, "non_finite"),
    ("exponent", True, "not_a_number"),
    ("bandwidth_hz", 0.0, "invalid_bandwidth"),
    ("bandwidth_hz", -20e6, "invalid_bandwidth"),
    ("bandwidth_hz", -math.inf, "non_finite"),
    ("bandwidth_hz", math.nan, "non_finite"),
    ("bandwidth_hz", True, "not_a_number"),
    ("bandwidth_hz", (20e6,), "invalid_shape"),
    ("noise_figure_db", math.nan, "non_finite"),
    ("noise_figure_db", -math.inf, "non_finite"),
    ("noise_figure_db", False, "not_a_number"),
]


def test_state_the_coverage_is_the_grid_and_three_arrays_of_one_entry_per_point() -> None:
    grid = np.asarray(GRID)
    result = coverage(grid_xy_m=grid)
    assert isinstance(result, CoverageBatchResult)
    assert tuple(fields_of(result)) == (
        "grid_xy_m",
        "best_rsrp_dbm",
        "best_server_index",
        "sinr_db",
    )
    assert_same(result.grid_xy_m, grid, what="grid_xy_m")
    # The result holds a grid of its own: the caller's array is neither the result's nor sealed.
    assert result.grid_xy_m is not grid
    assert grid.flags.writeable
    for name in ("best_rsrp_dbm", "best_server_index", "sinr_db"):
        array = getattr(result, name)
        assert array.shape == (4,), name
        assert not array.flags.writeable, name
    assert result.best_rsrp_dbm.dtype == np.float64
    assert result.sinr_db.dtype == np.float64
    assert result.best_server_index.dtype == np.int64
    assert result.grid_xy_m.dtype == np.float64
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(result, next(iter(fields_of(result))), None)


def test_transitions_each_point_is_served_by_its_strongest_station_under_interference() -> None:
    rng = np.random.default_rng(5)
    grid = np.asarray(rng.uniform(-200.0, 200.0, (40, 2)), dtype=np.float64)
    stations = np.column_stack(
        (rng.uniform(-200.0, 200.0, (6, 2)), np.asarray(rng.uniform(5.0, 50.0, 6)))
    )
    powers = np.asarray(rng.uniform(20.0, 40.0, 6), dtype=np.float64)
    frequencies = np.asarray(rng.choice([3.5e9, 3.51e9, 3.52e9, 2.6e9], 6), dtype=np.float64)
    gains = np.asarray(rng.uniform(0.0, 15.0, 6), dtype=np.float64)
    result = coverage(
        grid_xy_m=grid,
        station_pos_m=stations,
        station_tx_power_dbm=powers,
        station_freq_hz=frequencies,
        station_tx_gain_db=gains,
    )
    expected = scalar_coverage(
        grid.tolist(),
        stations.tolist(),
        powers=powers.tolist(),
        frequencies=frequencies.tolist(),
        gains=gains.tolist(),
    )
    assert_same(result.best_server_index, np.asarray(expected["best_server_index"]), what="index")
    for name in ("best_rsrp_dbm", "sinr_db"):
        assert_close(getattr(result, name), np.asarray(expected[name]), what=name)


def test_transitions_the_served_station_is_the_strongest_one_and_the_first_of_equals() -> None:
    three = STATIONS[:3]
    result = coverage(station_pos_m=three)
    assert result.best_server_index.tolist() == [0, 1, 1, 2]
    # The best reading of a point is the greatest of what every station delivers there.
    delivered = [coverage(station_pos_m=[station]).best_rsrp_dbm for station in three]
    assert_close(result.best_rsrp_dbm, np.max(delivered, axis=0), what="best_rsrp_dbm")
    twins = ((0.0, 0.0, 10.0), (0.0, 0.0, 10.0))
    alone = ((0.0, 0.0),)
    assert coverage(grid_xy_m=alone, station_pos_m=twins).best_server_index.tolist() == [0]
    louder = coverage(grid_xy_m=alone, station_pos_m=twins, station_tx_power_dbm=(23.0, 30.0))
    assert louder.best_server_index.tolist() == [1]


def test_transitions_one_station_alone_leaves_the_sinr_equal_to_the_snr() -> None:
    alone = coverage(station_pos_m=STATIONS[:1])
    noise_dbm = -174.0 + 10.0 * math.log10(20e6) + 5.0
    assert_same(alone.best_server_index, np.zeros(4, dtype=np.int64), what="best_server_index")
    assert_close(alone.sinr_db, alone.best_rsrp_dbm - noise_dbm, what="sinr_db")


def test_transitions_only_other_stations_of_an_overlapping_band_interfere() -> None:
    three = coverage(station_pos_m=STATIONS[:3])

    def fourth_at(frequency: float) -> CoverageBatchResult:
        return coverage(station_freq_hz=(3.5e9, 3.5e9, 3.5e9, frequency))

    # A station on another band, or on one that merely touches the served band, is not heard.
    for apart in (2.4e9, 3.48e9, 3.52e9):
        aside = fourth_at(apart)
        assert_same(aside.sinr_db, three.sinr_db, what=f"sinr_db beside {apart:g} Hz")
        assert_same(aside.best_rsrp_dbm, three.best_rsrp_dbm, what="best_rsrp_dbm")
    # On the served band a station interferes everywhere; over half of it, with half its power.
    whole, half = fourth_at(3.5e9), fourth_at(3.51e9)
    assert (whole.sinr_db < three.sinr_db).all()
    assert (half.sinr_db < three.sinr_db).all()
    assert (half.sinr_db > whole.sinr_db).all()


def test_transitions_the_grid_stands_at_its_height_and_a_station_may_stand_on_it() -> None:
    overhead = ((0.0, 0.0, 30.0),)
    under = ((0.0, 0.0),)
    free_space_db = 20.0 * math.log10(4.0 * math.pi * 3.5e9 / SPEED_OF_LIGHT_MPS)
    # A station 30 m up and a point 1.5 m up beneath it stand 28.5 m apart.
    result = coverage(grid_xy_m=under, station_pos_m=overhead)
    assert result.best_rsrp_dbm[0] == pytest.approx(
        23.0 - free_space_db - 30.0 * math.log10(28.5), rel=0.0, abs=TOLERANCE
    )
    # Where the point stands as high as the station, the loss is that of one metre.
    level = coverage(grid_xy_m=under, station_pos_m=overhead, grid_height_m=30.0)
    assert level.best_rsrp_dbm[0] == pytest.approx(23.0 - free_space_db, rel=0.0, abs=TOLERANCE)


def test_transitions_each_station_may_carry_its_own_power_frequency_and_gain() -> None:
    powers, frequencies, gains = (
        (20.0, 33.0, 26.0, 45.0),
        (3.5e9, 3.51e9, 3.5e9, 2.6e9),
        (0.0, 5.0, 0.0, 18.0),
    )
    result = coverage(
        station_tx_power_dbm=powers, station_freq_hz=frequencies, station_tx_gain_db=gains
    )
    expected = scalar_coverage(GRID, STATIONS, powers=powers, frequencies=frequencies, gains=gains)
    assert_same(
        result.best_server_index,
        np.asarray(expected["best_server_index"]),
        what="best_server_index",
    )
    for name in ("best_rsrp_dbm", "sinr_db"):
        assert_close(getattr(result, name), np.asarray(expected[name]), what=name)
    # A gain left unsaid is no gain.
    silent = coverage()
    assert_same(silent.sinr_db, coverage(station_tx_gain_db=0.0).sinr_db, what="sinr_db")


def test_refusal_a_coverage_with_no_station_is_refused() -> None:
    with pytest.raises(SchemaValidationError) as caught:
        compute_coverage_batch(GRID, np.zeros((0, 3)), 23.0, 3.5e9)
    assert caught.value.http_status == 400
    assert caught.value.details["reason"] == "empty_stations"


@pytest.mark.parametrize(("field", "value", "reason"), COVERAGE_REFUSALS)
def test_refusal_what_is_not_a_sound_coverage_is_refused(
    field: str, value: object, reason: str
) -> None:
    assert replaced(COVERAGE, field, value).details["reason"] == reason


def test_postconditions_an_exponent_of_one_is_still_a_model() -> None:
    result = coverage(exponent=1.0, station_pos_m=STATIONS[:1])
    expected = scalar_coverage(
        GRID, STATIONS[:1], powers=[23.0], frequencies=[3.5e9], gains=[0.0], exponent=1.0
    )
    assert_close(result.best_rsrp_dbm, np.asarray(expected["best_rsrp_dbm"]), what="best_rsrp_dbm")


def test_postconditions_a_grid_of_no_points_gives_empty_arrays() -> None:
    result = coverage(grid_xy_m=np.zeros((0, 2)))
    assert result.grid_xy_m.shape == (0, 2)
    assert all(
        getattr(result, name).shape == (0,)
        for name in ("best_rsrp_dbm", "best_server_index", "sinr_db")
    )


def test_postconditions_an_interference_too_strong_for_its_power_leaves_a_finite_ratio() -> None:
    stations = ((0.0, 0.0, 10.0), (0.0, 0.0, 10.0))
    point = ((0.0, 0.0),)
    # Two stations on one spot: the weaker reaches every point, and is served at none.
    result = coverage(
        grid_xy_m=point, station_pos_m=stations, station_tx_power_dbm=(4000.0, 3900.0)
    )
    assert result.best_server_index.tolist() == [0]
    assert np.isfinite(result.sinr_db).all()
    weaker = coverage(grid_xy_m=point, station_pos_m=stations[1:], station_tx_power_dbm=(3900.0,))
    # The interference stands so far above the noise that the ratio is the signal less it.
    assert_close(result.sinr_db, result.best_rsrp_dbm - weaker.best_rsrp_dbm, what="sinr_db")


def test_invariant_the_same_grid_gives_the_same_coverage_to_the_bit() -> None:
    first, second = coverage(), coverage()
    for name, array in arrays_of(first).items():
        assert_same(array, arrays_of(second)[name], what=name)
    assert first.sinr_db is not second.sinr_db


def test_invariant_the_order_of_the_stations_moves_the_index_and_no_reading() -> None:
    powers, gains = (23.0, 30.0, 23.0, 40.0), (0.0, 3.0, 0.0, 0.0)
    first = coverage(station_tx_power_dbm=powers, station_tx_gain_db=gains)
    order = (2, 0, 3, 1)
    second = coverage(
        station_pos_m=[STATIONS[index] for index in order],
        station_tx_power_dbm=[powers[index] for index in order],
        station_tx_gain_db=[gains[index] for index in order],
    )
    # In the second call each station has moved to the place ``order`` names: the first of the
    # first call's stations now stands second, and so on. A point is served by the same station.
    place_of = np.empty(len(order), dtype=np.int64)
    place_of[np.asarray(order, dtype=np.int64)] = np.arange(len(order))
    moved = place_of[first.best_server_index]
    assert_same(second.best_server_index, moved, what="best_server_index")
    assert_same(second.best_rsrp_dbm, first.best_rsrp_dbm, what="best_rsrp_dbm")
    assert_close(second.sinr_db, first.sinr_db, what="sinr_db")


def test_refusal_a_refused_coverage_leaves_the_caller_s_arrays_as_they_were() -> None:
    grid, stations = np.asarray(GRID), np.asarray(STATIONS)
    grid_before, stations_before = grid.copy(), stations.copy()
    coverage(grid_xy_m=grid, station_pos_m=stations)
    refusal(lambda: coverage(grid_xy_m=grid, station_pos_m=stations, station_freq_hz=0.0))
    refusal(lambda: coverage(grid_xy_m=grid, station_pos_m=np.zeros((0, 3))))
    assert_same(grid, grid_before, what="grid_xy_m")
    assert_same(stations, stations_before, what="station_pos_m")


# -- The Doppler matrix ----------------------------------------------------------------------------

#: Three transmitters: where each stands in metres, and how fast it moves in metres per second.
TRANSMITTERS: tuple[tuple[float, float, float], ...] = (
    (0.0, 0.0, 0.0),
    (500.0, 0.0, 300.0),
    (-200.0, 400.0, 0.0),
)
TRANSMITTER_SPEEDS: tuple[tuple[float, float, float], ...] = (
    (10.0, 0.0, 0.0),
    (-1500.0, 0.0, 0.0),
    (0.0, 0.0, 0.0),
)
#: Four receivers; the last stands where the third transmitter does.
RECEIVERS: tuple[tuple[float, float, float], ...] = (
    (100.0, 0.0, 0.0),
    (0.0, 500.0, 1.5),
    (600.0, 0.0, 1.5),
    (-200.0, 400.0, 0.0),
)
RECEIVER_SPEEDS: tuple[tuple[float, float, float], ...] = (
    (0.0, 0.0, 0.0),
    (5.0, 5.0, 0.0),
    (0.0, 20.0, 0.0),
    (15.0, -15.0, 0.0),
)
#: The four matrices of a Doppler result.
DOPPLER_FIELDS = ("doppler_shift_hz", "radial_velocity_mps", "delay_s", "phase_rate_rad_s")


def doppler(
    *,
    tx_pos_m: npt.ArrayLike = TRANSMITTERS,
    tx_vel_mps: npt.ArrayLike = TRANSMITTER_SPEEDS,
    rx_pos_m: npt.ArrayLike = RECEIVERS,
    rx_vel_mps: npt.ArrayLike = RECEIVER_SPEEDS,
    carrier_freq_hz: npt.ArrayLike = 3.5e9,
    compute_backend: str | None = "numpy",
) -> DopplerMatrixResult:
    """The Doppler matrix of the scene above at 3.5 GHz on NumPy, with a test's own arguments."""
    return compute_doppler_matrix(
        tx_pos_m,
        tx_vel_mps,
        rx_pos_m,
        rx_vel_mps,
        carrier_freq_hz,
        compute_backend=compute_backend,
    )


def scalar_doppler(
    transmitters: Sequence[Sequence[float]],
    transmitter_speeds: Sequence[Sequence[float]],
    receivers: Sequence[Sequence[float]],
    receiver_speeds: Sequence[Sequence[float]],
    carrier_freq_hz: float,
) -> dict[str, list[list[float]]]:
    """The Doppler matrix as a textbook states it, one pair at a time.

    The range grows when the pair moves apart. The shift is minus its rate over the speed of
    light, times the carrier: an approaching pair shifts up.
    """
    ranges_m: list[list[float]] = []
    range_rates_mps: list[list[float]] = []
    for position, velocity in zip(transmitters, transmitter_speeds, strict=True):
        distances, rates = [], []
        for other, other_velocity in zip(receivers, receiver_speeds, strict=True):
            offset = [b - a for a, b in zip(position, other, strict=True)]
            distance = math.sqrt(sum(step * step for step in offset))
            distances.append(distance)
            rates.append(0.0)
            if distance > 0.0:
                motion = [b - a for a, b in zip(velocity, other_velocity, strict=True)]
                rates[-1] = sum(v * step for v, step in zip(motion, offset, strict=True)) / distance
        ranges_m.append(distances)
        range_rates_mps.append(rates)
    shifts = [
        [(-rate / SPEED_OF_LIGHT_MPS) * carrier_freq_hz for rate in row] for row in range_rates_mps
    ]
    return {
        "doppler_shift_hz": shifts,
        "radial_velocity_mps": range_rates_mps,
        "delay_s": [[distance / SPEED_OF_LIGHT_MPS for distance in row] for row in ranges_m],
        "phase_rate_rad_s": [[2.0 * math.pi * shift for shift in row] for row in shifts],
    }


#: How a test puts one argument in the place of another.
DOPPLER: dict[str, Callable[[npt.ArrayLike], object]] = {
    "tx_pos_m": lambda value: doppler(tx_pos_m=value),
    "tx_vel_mps": lambda value: doppler(tx_vel_mps=value),
    "rx_pos_m": lambda value: doppler(rx_pos_m=value),
    "rx_vel_mps": lambda value: doppler(rx_vel_mps=value),
    "carrier_freq_hz": lambda value: doppler(carrier_freq_hz=value),
}

#: An argument no sound Doppler matrix is computed from: what it was given, and why it is refused.
DOPPLER_REFUSALS: list[tuple[str, object, str]] = [
    ("tx_pos_m", ((0.0, 0.0),), "invalid_shape"),
    ("tx_pos_m", (0.0, 0.0, 0.0), "invalid_shape"),
    ("tx_pos_m", np.zeros((3, 3, 1)), "invalid_shape"),
    ("tx_pos_m", 1.0, "invalid_shape"),
    ("rx_pos_m", ((0.0, 0.0, 0.0),), "invalid_shape"),
    ("tx_vel_mps", ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)), "invalid_shape"),
    ("rx_vel_mps", np.zeros((5, 3)), "invalid_shape"),
    ("rx_vel_mps", ((0.0, 0.0),), "invalid_shape"),
    ("tx_pos_m", ((0.0, 0.0, math.nan),), "non_finite"),
    ("rx_pos_m", ((0.0, 0.0, 0.0),) * 3 + ((0.0, math.inf, 0.0),), "non_finite"),
    ("tx_vel_mps", ((0.0, -math.inf, 0.0),), "non_finite"),
    ("tx_pos_m", ((True, False, False),), "not_a_number"),
    ("rx_vel_mps", ((0.0, 0.0, 0.0),) * 3 + ((False, False, False),), "not_a_number"),
    ("carrier_freq_hz", 0.0, "invalid_frequency"),
    ("carrier_freq_hz", -3.5e9, "invalid_frequency"),
    ("carrier_freq_hz", math.nan, "non_finite"),
    ("carrier_freq_hz", math.inf, "non_finite"),
    ("carrier_freq_hz", True, "not_a_number"),
    ("carrier_freq_hz", "3.5e9", "not_a_number"),
    ("carrier_freq_hz", (3.5e9,), "invalid_shape"),
]


def test_state_the_doppler_matrix_is_four_read_only_float64_matrices_of_every_pair() -> None:
    result = doppler()
    assert isinstance(result, DopplerMatrixResult)
    assert tuple(fields_of(result)) == DOPPLER_FIELDS
    assert_held(result, (3, 4))


def test_transitions_every_pair_is_the_pair_the_textbook_states() -> None:
    result = doppler()
    expected = scalar_doppler(TRANSMITTERS, TRANSMITTER_SPEEDS, RECEIVERS, RECEIVER_SPEEDS, 3.5e9)
    for name in DOPPLER_FIELDS:
        assert_close(getattr(result, name), np.asarray(expected[name]), what=name)
    rng = np.random.default_rng(8)
    transmitters = np.asarray(rng.uniform(-500.0, 500.0, (5, 3)), dtype=np.float64)
    transmitter_speeds = np.asarray(rng.uniform(-30.0, 30.0, (5, 3)), dtype=np.float64)
    receivers = np.asarray(rng.uniform(-500.0, 500.0, (4, 3)), dtype=np.float64)
    receiver_speeds = np.asarray(rng.uniform(-30.0, 30.0, (4, 3)), dtype=np.float64)
    receivers[1] = transmitters[4]  # one receiver stands where one transmitter does
    scattered = doppler(
        tx_pos_m=transmitters,
        tx_vel_mps=transmitter_speeds,
        rx_pos_m=receivers,
        rx_vel_mps=receiver_speeds,
        carrier_freq_hz=28e9,
    )
    expected = scalar_doppler(
        transmitters.tolist(),
        transmitter_speeds.tolist(),
        receivers.tolist(),
        receiver_speeds.tolist(),
        28e9,
    )
    assert scattered.doppler_shift_hz.shape == (5, 4)
    for name in DOPPLER_FIELDS:
        assert_close(getattr(scattered, name), np.asarray(expected[name]), what=name)


def test_transitions_an_approaching_pair_shifts_up_and_a_receding_pair_shifts_down() -> None:
    shift = 10.0 * 3.5e9 / SPEED_OF_LIGHT_MPS
    still, closing, ahead = ((0.0, 0.0, 0.0),), ((10.0, 0.0, 0.0),), ((100.0, 0.0, 0.0),)
    approaching = doppler(tx_pos_m=still, tx_vel_mps=closing, rx_pos_m=ahead, rx_vel_mps=still)
    assert approaching.radial_velocity_mps[0, 0] == pytest.approx(-10.0, rel=0.0, abs=TOLERANCE)
    assert approaching.doppler_shift_hz[0, 0] == pytest.approx(shift, rel=1e-12)
    assert approaching.doppler_shift_hz[0, 0] > 0.0
    # The receiver leaving as fast opens the range at the same rate, and shifts the other way.
    receding = doppler(tx_pos_m=still, tx_vel_mps=still, rx_pos_m=ahead, rx_vel_mps=closing)
    assert receding.radial_velocity_mps[0, 0] == pytest.approx(10.0, rel=0.0, abs=TOLERANCE)
    assert receding.doppler_shift_hz[0, 0] == pytest.approx(-shift, rel=1e-12)
    # Both moving apart doubles the shift.
    backing = ((-10.0, 0.0, 0.0),)
    apart = doppler(tx_pos_m=still, tx_vel_mps=backing, rx_pos_m=ahead, rx_vel_mps=closing)
    assert apart.doppler_shift_hz[0, 0] == pytest.approx(-2.0 * shift, rel=1e-12)


def test_transitions_a_pair_that_only_moves_sideways_has_no_shift() -> None:
    origin, ahead = ((0.0, 0.0, 0.0),), ((100.0, 0.0, 0.0),)
    across = doppler(
        tx_pos_m=origin, tx_vel_mps=((0.0, 10.0, 0.0),), rx_pos_m=ahead, rx_vel_mps=origin
    )
    for name in ("doppler_shift_hz", "radial_velocity_mps", "phase_rate_rad_s"):
        assert getattr(across, name)[0, 0] == 0.0, name
    assert not np.signbit(across.doppler_shift_hz[0, 0])


def test_transitions_a_coincident_pair_has_no_radial_velocity_and_no_delay() -> None:
    same, moving = ((5.0, -2.0, 1.5),), ((30.0, -40.0, 0.0),)
    result = doppler(tx_pos_m=same, tx_vel_mps=moving, rx_pos_m=same, rx_vel_mps=same)
    for name in DOPPLER_FIELDS:
        assert getattr(result, name)[0, 0] == 0.0, name
        assert getattr(doppler(), name)[2, 3] == 0.0, name


def test_transitions_the_delay_is_the_range_over_the_speed_of_light() -> None:
    still = ((0.0, 0.0, 0.0),)
    result = doppler(
        tx_pos_m=still, tx_vel_mps=still, rx_pos_m=((3.0, 4.0, 0.0),), rx_vel_mps=still
    )
    assert result.delay_s[0, 0] == pytest.approx(5.0 / SPEED_OF_LIGHT_MPS, rel=1e-12)
    assert result.doppler_shift_hz[0, 0] == pytest.approx(
        (-result.radial_velocity_mps[0, 0] / SPEED_OF_LIGHT_MPS) * 3.5e9, rel=1e-12
    )
    assert result.phase_rate_rad_s[0, 0] == pytest.approx(
        2.0 * math.pi * result.doppler_shift_hz[0, 0], rel=1e-12
    )


@pytest.mark.parametrize(("field", "value", "reason"), DOPPLER_REFUSALS)
def test_refusal_what_is_not_a_sound_doppler_matrix_is_refused(
    field: str, value: object, reason: str
) -> None:
    assert replaced(DOPPLER, field, value).details["reason"] == reason


def test_postconditions_a_side_with_no_node_gives_an_empty_matrix_of_the_right_shape() -> None:
    none = np.zeros((0, 3))
    assert_held(doppler(tx_pos_m=none, tx_vel_mps=none), (0, 4))
    assert_held(doppler(rx_pos_m=none, rx_vel_mps=none), (3, 0))


def test_invariant_the_same_nodes_give_the_same_matrix_to_the_bit() -> None:
    first, second = doppler(), doppler()
    for name, array in arrays_of(first).items():
        assert_same(array, arrays_of(second)[name], what=name)


def test_invariant_the_range_changes_at_the_same_rate_seen_from_either_end() -> None:
    backward = doppler(
        tx_pos_m=RECEIVERS,
        tx_vel_mps=RECEIVER_SPEEDS,
        rx_pos_m=TRANSMITTERS,
        rx_vel_mps=TRANSMITTER_SPEEDS,
    )
    for name in DOPPLER_FIELDS:
        assert_close(getattr(doppler(), name), getattr(backward, name).T, what=name)


def test_invariant_a_velocity_shared_by_every_node_changes_no_reading() -> None:
    drift = np.asarray((2000.0, -300.0, 10.0))
    carried = doppler(
        tx_vel_mps=np.asarray(TRANSMITTER_SPEEDS) + drift,
        rx_vel_mps=np.asarray(RECEIVER_SPEEDS) + drift,
    )
    for name in ("radial_velocity_mps", "doppler_shift_hz", "phase_rate_rad_s"):
        assert_close(getattr(carried, name), getattr(doppler(), name), what=name)
    assert_same(carried.delay_s, doppler().delay_s, what="delay_s")


def test_refusal_a_refused_matrix_leaves_the_caller_s_arrays_as_they_were() -> None:
    positions = np.asarray(TRANSMITTERS)
    positions_before = positions.copy()
    doppler(tx_pos_m=positions)
    refusal(lambda: doppler(tx_pos_m=positions, carrier_freq_hz=0.0))
    refusal(lambda: doppler(tx_pos_m=positions, rx_vel_mps=np.zeros((4, 2))))
    assert_same(positions, positions_before, what="tx_pos_m")


# -- The compute backend ---------------------------------------------------------------------------


def link_arrays(compute_backend: str | None, *, backwards: bool = False) -> dict[str, Array]:
    """The link budget of three links, given forwards or as arrays read backwards."""
    distances = np.asarray(LINKS)
    frequencies = np.asarray((3.5e9, 2.4e9, 3.5e9))
    interference = np.asarray((-90.0, -80.0, -70.0))
    if backwards:
        distances, frequencies, interference = (
            distances[::-1],
            frequencies[::-1],
            interference[::-1],
        )
    return arrays_of(
        link(
            distance_m=distances,
            freq_hz=frequencies,
            interference_dbm=interference,
            compute_backend=compute_backend,
        )
    )


def sweep_arrays(compute_backend: str | None, *, backwards: bool = False) -> dict[str, Array]:
    """A sweep: it takes no array from its caller, so reading backwards changes nothing."""
    return arrays_of(sweep(num_trials=256, compute_backend=compute_backend))


def coverage_arrays(compute_backend: str | None, *, backwards: bool = False) -> dict[str, Array]:
    """The coverage of four points by four stations, given forwards or read backwards."""
    grid, stations = np.asarray(GRID), np.asarray(STATIONS)
    powers, gains = np.asarray((23.0, 30.0, 23.0, 40.0)), np.asarray((0.0, 3.0, 0.0, 18.0))
    if backwards:
        grid, stations, powers, gains = grid[::-1], stations[::-1], powers[::-1], gains[::-1]
    return arrays_of(
        coverage(
            grid_xy_m=grid,
            station_pos_m=stations,
            station_tx_power_dbm=powers,
            station_tx_gain_db=gains,
            compute_backend=compute_backend,
        )
    )


def doppler_arrays(compute_backend: str | None, *, backwards: bool = False) -> dict[str, Array]:
    """The Doppler matrix of the scene, given forwards or as arrays read backwards."""
    transmitters, receivers = np.asarray(TRANSMITTERS), np.asarray(RECEIVERS)
    transmitter_speeds, receiver_speeds = (
        np.asarray(TRANSMITTER_SPEEDS),
        np.asarray(RECEIVER_SPEEDS),
    )
    if backwards:
        transmitters, transmitter_speeds = transmitters[::-1], transmitter_speeds[::-1]
        receivers, receiver_speeds = receivers[::-1], receiver_speeds[::-1]
    return arrays_of(
        doppler(
            tx_pos_m=transmitters,
            tx_vel_mps=transmitter_speeds,
            rx_pos_m=receivers,
            rx_vel_mps=receiver_speeds,
            compute_backend=compute_backend,
        )
    )


#: One sound call of each kernel on a named compute backend, as the arrays of its result. Given
#: ``backwards`` the arrays reach the kernel as views of a negative stride, which the array library
#: has to take as it takes a contiguous array.
CALLS: dict[str, Callable[..., dict[str, Array]]] = {
    "link_budget": link_arrays,
    "monte_carlo_sweep": sweep_arrays,
    "coverage": coverage_arrays,
    "doppler": doppler_arrays,
}
KERNELS = list(CALLS)

#: The modules that name ``resolve_backend`` for a kernel.
MODULES = (link_module, sweep_module, coverage_module, doppler_module)


def module_of(name: str, **attributes: Any) -> ModuleType:
    """A package or a submodule, with the attributes a stand-in for ``torch`` is asked for."""
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def named_cuda(*arguments: object, **keywords: object) -> ComputeBackend:
    """What a host answers to any question about its compute backend: NVIDIA CUDA."""
    return backend_of("cuda", "cuda:0")


@pytest.fixture
def without_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes ``import torch`` fail, as on a host where PyTorch is not installed."""
    monkeypatch.setitem(sys.modules, "torch", cast(ModuleType, None))


@pytest.fixture
def torch_without_cuda(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``torch`` that imports, and answers the kernel's question about CUDA with no."""
    monkeypatch.setitem(
        sys.modules,
        "torch",
        module_of("torch", cuda=module_of("torch.cuda", is_available=lambda: False)),
    )


# -- A stand-in for PyTorch that computes --------------------------------------------------------


class Tensor:
    """A tensor as the four kernels use one: a float64 or a boolean array under PyTorch's names.

    It combines with another tensor or with a number, as a tensor of the real library does, and
    keeps its rule that a boolean tensor combines with a boolean one alone.
    """

    def __init__(self, array: npt.NDArray[Any]) -> None:
        self.array = np.asarray(array)

    @staticmethod
    def plain(value: object) -> npt.NDArray[Any]:
        """The array behind ``value``, which is a tensor or a number and nothing else."""
        if isinstance(value, Tensor):
            return value.array
        if isinstance(value, numbers.Real) and not isinstance(value, bool):
            return np.asarray(value, dtype=np.float64)
        raise TypeError(f"a tensor combines with a tensor or a number, not {type(value).__name__}")

    def combine(self, other: object, operation: Callable[[Any, Any], Any]) -> Tensor:
        return Tensor(operation(self.array, self.plain(other)))

    def __add__(self, other: object) -> Tensor:
        return self.combine(other, np.add)

    def __radd__(self, other: object) -> Tensor:
        return self.combine(other, lambda left, right: right + left)

    def __sub__(self, other: object) -> Tensor:
        return self.combine(other, np.subtract)

    def __rsub__(self, other: object) -> Tensor:
        return self.combine(other, lambda left, right: right - left)

    def __mul__(self, other: object) -> Tensor:
        return self.combine(other, np.multiply)

    def __rmul__(self, other: object) -> Tensor:
        return self.combine(other, lambda left, right: right * left)

    def __truediv__(self, other: object) -> Tensor:
        return self.combine(other, np.divide)

    def __neg__(self) -> Tensor:
        return Tensor(-self.array)

    def __rpow__(self, base: object) -> Tensor:
        return self.combine(base, lambda left, right: np.power(right, left))

    def __gt__(self, other: object) -> Tensor:
        return self.combine(other, np.greater)

    def boolean(self) -> npt.NDArray[np.bool_]:
        """The tensor as a boolean array, if a boolean one is what it is."""
        if self.array.dtype != np.bool_:
            raise TypeError("a boolean tensor is needed here, and a float64 tensor was given")
        return cast("npt.NDArray[np.bool_]", self.array)

    def __and__(self, other: Tensor) -> Tensor:
        return Tensor(self.boolean() & other.boolean())

    def __invert__(self) -> Tensor:
        return Tensor(~self.boolean())

    def __getitem__(self, item: Any) -> Tensor:
        return Tensor(self.array[item])

    def amax(self, dim: int) -> Tensor:
        return Tensor(self.array.max(axis=dim))

    def argmax(self, dim: int) -> Tensor:
        return Tensor(self.array.argmax(axis=dim))

    def sum(self, dim: int) -> Tensor:
        return Tensor(self.array.sum(axis=dim))

    def cpu(self) -> Tensor:
        return self

    def numpy(self) -> npt.NDArray[Any]:
        return self.array


def stand_in_torch(*, cuda: bool) -> ModuleType:
    """PyTorch as a host without the library can run the kernels with.

    It computes with NumPy under the names the kernels use, and keeps three rules of the real
    library that its first review of these kernels found to matter: ``torch.tensor`` refuses an
    array of a negative stride, ``torch.full_like`` takes a number and never a tensor as the value
    it writes, and a tensor combines with a tensor or a number alone. It stands for no more: the
    parity test that imports the real library stays the authority where that library is installed.
    """
    boolean, double = object(), object()

    def tensor(array: npt.NDArray[Any], dtype: object = None, device: object = None) -> Tensor:
        if any(stride < 0 for stride in array.strides):
            raise ValueError("At least one stride in the given numpy array is negative")
        return Tensor(np.asarray(array, dtype=np.bool_ if dtype is boolean else np.float64))

    def full_like(array: Tensor, fill: object) -> Tensor:
        if isinstance(fill, Tensor):
            raise TypeError(
                "full_like(): argument 'fill_value' (position 2) must be Number, not Tensor"
            )
        return Tensor(np.full(array.array.shape, fill, dtype=array.array.dtype))

    def where(mask: Tensor, array: Tensor, other: Tensor) -> Tensor:
        return Tensor(np.where(mask.array, array.array, other.array))

    def named(
        operation: Callable[[Any, Any], Any],
    ) -> Callable[[Tensor, Tensor], Tensor]:
        return lambda first, second: Tensor(operation(first.array, second.array))

    linalg = module_of(
        "torch.linalg",
        vector_norm=lambda offsets, dim: Tensor(np.linalg.norm(offsets.array, axis=dim)),
    )
    return module_of(
        "torch",
        __version__="stand-in",
        bool=boolean,
        float64=double,
        device=lambda name: name,
        tensor=tensor,
        full_like=full_like,
        where=where,
        maximum=named(np.maximum),
        minimum=named(np.minimum),
        log10=lambda values: Tensor(np.log10(values.array)),
        linalg=linalg,
        cuda=module_of(
            "torch.cuda", is_available=lambda: cuda, get_device_name=lambda index: "a stand-in"
        ),
        version=module_of("torch.version", cuda="a stand-in" if cuda else None),
    )


@pytest.fixture
def torch_host(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Puts a stand-in for PyTorch on the host, where ``import torch`` then answers with it."""
    return lambda **keywords: monkeypatch.setitem(sys.modules, "torch", stand_in_torch(**keywords))


@pytest.mark.parametrize("kernel", KERNELS)
def test_backend_left_unset_and_numpy_give_the_same_numbers(
    without_torch: None, kernel: str
) -> None:
    for field, array in CALLS[kernel]("numpy").items():
        assert_same(array, CALLS[kernel](None)[field], what=f"{kernel}.{field}")


@pytest.mark.parametrize("kernel", KERNELS)
@pytest.mark.parametrize("compute_backend", ["cuda", "torch_cpu"])
def test_backend_a_pytorch_compute_backend_without_pytorch_refuses_to_compute(
    without_torch: None, kernel: str, compute_backend: str
) -> None:
    """A compute backend asked for by name is never stood in for by NumPy."""
    with pytest.raises(EngineUnavailableError) as refused:
        CALLS[kernel](compute_backend)
    assert refused.value.http_status == 503
    assert refused.value.error_code == "ENGINE_UNAVAILABLE"


@pytest.mark.parametrize("kernel", KERNELS)
def test_backend_cuda_without_a_cuda_device_refuses_to_compute(
    monkeypatch: pytest.MonkeyPatch, torch_without_cuda: None, kernel: str
) -> None:
    """A host whose probe names CUDA where PyTorch reports no device: refused all the same."""
    for module in MODULES:
        monkeypatch.setattr(module, "resolve_backend", named_cuda)
    with pytest.raises(EngineUnavailableError) as refused:
        CALLS[kernel]("cuda")
    assert refused.value.http_status == 503


@pytest.mark.parametrize("kernel", KERNELS)
@pytest.mark.parametrize(
    "compute_backend", ["", "auto", "mps", "torch-mps", "torch-cpu", "CUDA", 1, True]
)
def test_refusal_a_compute_backend_that_is_not_one_of_the_three_names_is_refused(
    kernel: str, compute_backend: object
) -> None:
    error = refusal(lambda: CALLS[kernel](cast("str | None", compute_backend)))
    assert error.details["reason"] == "invalid_compute_backend"


@pytest.mark.parametrize("backwards", [False, True], ids=["forwards", "reversed"])
@pytest.mark.parametrize("kernel", KERNELS)
def test_backend_pytorch_gives_the_numpy_numbers_where_pytorch_is_installed(
    kernel: str, backwards: bool
) -> None:
    """Runs where PyTorch is installed.

    It covers PyTorch's CPU compute backend, its CUDA one where the host has NVIDIA CUDA, and the
    arrays given as views of a negative stride.
    """
    torch = pytest.importorskip("torch")
    kinds = ["torch_cpu", "cuda"] if torch.cuda.is_available() else ["torch_cpu"]
    reference = CALLS[kernel]("numpy", backwards=backwards)
    for kind in kinds:
        for field, array in CALLS[kernel](kind, backwards=backwards).items():
            assert_close(array, reference[field], what=f"{kernel}.{field} on {kind}")


def test_the_stand_in_for_pytorch_keeps_the_rules_the_review_found() -> None:
    """The stand-in is held to what it claims, so that the tests built on it keep their force."""
    torch = stand_in_torch(cuda=False)
    backwards = np.arange(3.0)[::-1]
    assert any(stride < 0 for stride in backwards.strides)
    with pytest.raises(ValueError, match="negative"):
        torch.tensor(backwards)
    with pytest.raises(TypeError, match="must be Number"):
        torch.full_like(torch.tensor(np.zeros(3)), torch.tensor(np.zeros(3)))
    with pytest.raises(TypeError, match="boolean"):
        torch.tensor(np.arange(3.0)) & torch.tensor(np.asarray([True, False, True]))


@pytest.mark.parametrize("kernel", KERNELS)
def test_backend_torch_cpu_is_asked_for_as_the_cpu_of_every_host(
    monkeypatch: pytest.MonkeyPatch, torch_host: Callable[..., None], kernel: str
) -> None:
    """``"torch_cpu"`` names PyTorch on the CPU, on a host that has CUDA as much as on one without.

    Left to its default the resolution prefers CUDA, answers ``"cuda"`` on such a host, and the
    kernel then refuses the compute backend its caller asked for.
    """
    asked: list[dict[str, object]] = []

    def resolving(**keywords: object) -> ComputeBackend:
        asked.append(keywords)
        return backend_of("torch_cpu")

    for module in MODULES:
        monkeypatch.setattr(module, "resolve_backend", resolving)
    torch_host(cuda=True)
    computed = CALLS[kernel]("torch_cpu")
    # The NumPy numbers are taken afterwards, so that ``asked`` holds the one call under test.
    assert asked == [{"prefer_cuda": False, "allow_torch_cpu": True}]
    for field, array in computed.items():
        assert_close(array, CALLS[kernel]("numpy")[field], what=f"{kernel}.{field}")


#: The compute backends a host offers: one with PyTorch and no CUDA takes NumPy and PyTorch on
#: the CPU, and one with CUDA takes those and CUDA. Each row is ``(the host has CUDA, the name)``.
HOSTS: list[tuple[bool, str | None]] = [
    (False, "numpy"),
    (False, "torch_cpu"),
    (False, None),
    (True, "numpy"),
    (True, "torch_cpu"),
    (True, "cuda"),
    (True, None),
]
HOST_NAMES = [
    "cpu host, numpy",
    "cpu host, torch_cpu",
    "cpu host, the host's",
    "cuda host, numpy",
    "cuda host, torch_cpu",
    "cuda host, cuda",
    "cuda host, the host's",
]


@pytest.mark.parametrize("backwards", [False, True], ids=["forwards", "reversed"])
@pytest.mark.parametrize(("has_cuda", "compute_backend"), HOSTS, ids=HOST_NAMES)
@pytest.mark.parametrize("kernel", KERNELS)
def test_backend_through_pytorch_every_kernel_gives_the_numpy_numbers(
    torch_host: Callable[..., None],
    kernel: str,
    has_cuda: bool,
    compute_backend: str | None,
    backwards: bool,
) -> None:
    """Every kernel computes the NumPy numbers through its PyTorch branch, on the stand-in.

    The branch runs on a host with CUDA and on one without, with the arrays given forwards and as
    views of a negative stride. The first review of these kernels found the coverage writing a
    tensor where PyTorch takes a number, a reversed array refused by ``torch.tensor``, and
    ``"torch_cpu"`` refused on a host with CUDA.
    """
    torch_host(cuda=has_cuda)
    reference = CALLS[kernel]("numpy", backwards=backwards)
    for field, array in CALLS[kernel](compute_backend, backwards=backwards).items():
        assert_close(array, reference[field], what=f"{kernel}.{field}")


@pytest.mark.parametrize("kernel", KERNELS)
def test_backend_cuda_is_refused_on_a_host_whose_pytorch_has_no_cuda(
    torch_host: Callable[..., None], kernel: str
) -> None:
    torch_host(cuda=False)
    with pytest.raises(EngineUnavailableError) as refused:
        CALLS[kernel]("cuda")
    assert refused.value.http_status == 503


# -- The process around the kernels ----------------------------------------------------------------


def test_invariant_no_kernel_touches_the_global_random_or_error_state() -> None:
    stream_before, errors_before = np.random.get_state(), np.geterr()
    for call in CALLS.values():
        call("numpy")
    stream_after = np.random.get_state()
    assert np.geterr() == errors_before
    assert stream_after[2] == stream_before[2]
    assert_same(stream_after[1], stream_before[1], what="the key of the global stream")
