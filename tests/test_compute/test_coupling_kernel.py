"""The batched ``Interference Coupling`` kernel (seam: ``wsim.compute.kernels.coupling``).

Every function is checked against a scalar reference in plain Python, and the pruning mask also
against the engine's own ``Interference Coupling`` graph, which judges the same pairs by the same
rules. The reference engine's wiring is checked against the NumPy formulas ``channel.py``
computed by itself before the kernel existed.

Nothing here depends on the machine. Where a number is judged, the kernel is given the NumPy
compute backend by name, so a host with a GPU runs the same assertions. PyTorch is imported by
one parity test alone, which skips where it is not installed; the stand-ins for it only show the
kernel refusing a compute backend that is not there.
"""

from __future__ import annotations

import inspect
import math
import sys
import time
import warnings
from collections.abc import Callable, Iterator, Mapping
from types import ModuleType
from typing import Any, cast

import numpy as np
import numpy.typing as npt
import pytest

import wsim.engine_ref.channel as channel_module
from wsim.compiler import compile_scenario
from wsim.compute import ComputeBackend, ComputeBackendKind
from wsim.compute.kernels.coupling import (
    BandOverlapResult,
    PairwiseGeometry,
    compute_band_overlap,
    compute_in_band_power_dbm,
    coupling_prune_mask,
    pairwise_geometry,
)
from wsim.contracts import (
    ChannelAuthorityMode,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    InterferencePruningPolicy,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
)
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.channel import ChannelAuthority, unit_vectors_rows
from wsim.engine_ref.dual_graph import CouplingSnapshot, InterferenceCouplingGraph
from wsim.engine_ref.primitives import IsotropicAntenna
from wsim.engine_ref.world import SimulationWorld

#: One case of physical quantities: the per-transmitter, per-receiver and per-pair arrays.
Case = dict[str, npt.NDArray[Any]]
#: One band: its centre frequency and its width, in Hz.
Band = tuple[float, float]

#: What a result may differ from its reference, in absolute terms.
TOLERANCE = 1e-12
#: The sides of the matrices the sweeps run on, from nothing to a few dozen.
SIZES = [0, 1, 7, 64]


# -- What the tests give the kernel --------------------------------------------------------------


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


NUMPY = backend_of("numpy")
#: The two compute backends that compute with PyTorch.
PYTORCH = [backend_of("torch_cpu"), backend_of("cuda", "cuda:0")]

FUNCTIONS: dict[str, Callable[..., Any]] = {
    "pairwise_geometry": pairwise_geometry,
    "compute_band_overlap": compute_band_overlap,
    "compute_in_band_power_dbm": compute_in_band_power_dbm,
    "coupling_prune_mask": coupling_prune_mask,
}
KERNEL_NAMES = list(FUNCTIONS)


def coupling_case(seed: int, sources: int, receivers: int) -> Case:
    """The physical quantities of ``sources x receivers`` ordered pairs, drawn from a seed.

    A quarter of the pairs share no band and a fifth are no candidates, so every rule has pairs to
    drop. The powers are negative, as powers in dBm are.
    """
    rng = np.random.default_rng(seed)
    size = (sources, receivers)
    return {
        "candidate": np.asarray(rng.random(size) > 0.2, dtype=np.bool_),
        "overlap_hz": np.where(
            rng.random(size) < 0.25, 0.0, np.asarray(rng.uniform(1e3, 4e7, size))
        ),
        "tx_psd_dbm_hz": np.asarray(rng.uniform(-90.0, -30.0, sources), dtype=np.float64),
        "noise_dbm": np.asarray(rng.uniform(-120.0, -80.0, receivers), dtype=np.float64),
        "coupling_db": np.asarray(rng.uniform(-150.0, -40.0, size), dtype=np.float64),
        "rx_gain_db": np.asarray(rng.uniform(0.0, 30.0, size), dtype=np.float64),
        "distance_m": np.asarray(rng.uniform(1.0, 5e3, size), dtype=np.float64),
    }


def exact_case() -> Case:
    """A case whose powers are round numbers: every in-band power is exactly ``-30`` dBm.

    ``10 * log10(1 Hz)`` is exactly 0 dB, so nothing has to be rounded. Two receivers stand at the
    ends of 3-4-5 triangles, exactly 5 m away; the third is exactly 6 m away.
    """
    return {
        "candidate": np.ones((2, 3), dtype=np.bool_),
        "overlap_hz": np.ones((2, 3)),
        "tx_psd_dbm_hz": np.full(2, -30.0),
        "noise_dbm": np.full(3, -100.0),
        "coupling_db": np.zeros((2, 3)),
        "rx_gain_db": np.zeros((2, 3)),
        "distance_m": np.asarray([[3.0, 5.0, 6.0], [5.0, 3.0, 6.0]]),
    }


def valid_arguments() -> dict[str, dict[str, npt.ArrayLike]]:
    """Well-formed arguments of each kernel, on three sources and two receivers.

    The two sides differ in length, so an array meant for one side cannot pass for the other's.
    """
    case = coupling_case(seed=2, sources=3, receivers=2)
    positions = np.arange(9.0, dtype=np.float64).reshape(3, 3)
    centres, widths = np.asarray([2.4e9, 5.8e9]), np.asarray([20e6, 40e6])
    return {
        "pairwise_geometry": {
            "source_positions_m": positions,
            "receiver_positions_m": positions,
        },
        "compute_band_overlap": {
            "src_centers_hz": centres,
            "src_bandwidths_hz": widths,
            "dst_centers_hz": centres,
            "dst_bandwidths_hz": widths,
        },
        "compute_in_band_power_dbm": {
            "tx_psd_dbm_hz": case["tx_psd_dbm_hz"],
            "coupling_db": case["coupling_db"],
            "rx_gain_db": case["rx_gain_db"],
            "overlap_hz": case["overlap_hz"],
        },
        "coupling_prune_mask": {**case, "min_i_over_n_db": -10.0},
    }


def run_kernel(
    kind: str, arguments: Mapping[str, npt.ArrayLike], backend: ComputeBackend | None
) -> npt.NDArray[Any]:
    """Run the kernel ``kind`` on ``arguments`` and give the one array it is judged by."""
    outcome = FUNCTIONS[kind](**arguments, backend=backend)
    if isinstance(outcome, PairwiseGeometry):
        return outcome.distance_m
    if isinstance(outcome, BandOverlapResult):
        return outcome.overlap_hz
    assert isinstance(outcome, np.ndarray)
    return outcome


def positions_of(layout: str, size: int, seed: int = 0) -> npt.NDArray[np.float64]:
    """``size`` positions laid out one way: the same point, a line, opposite ends, or scattered.

    Scattered positions lie within 1.5 km of the origin. A distance there is below 2.6 km, where
    one float64 ulp is 0.45e-12: the parity bound can tell one ulp from two.
    """
    if layout == "the same point":
        return np.tile(np.array([5.0, -2.0, 1.5]), (size, 1))
    if layout == "a line":
        return np.stack((np.arange(size) * 37.5, np.zeros(size), np.full(size, 1.5)), axis=1)
    if layout == "opposite ends":
        signs = np.where(np.arange(size) % 2 == 0, 1.0, -1.0)
        ends = np.asarray(signs[:, None] * np.array([300.0, 400.0, 0.0]), dtype=np.float64)
        return ends
    return np.asarray(
        np.random.default_rng(seed).uniform(-1.5e3, 1.5e3, (size, 3)), dtype=np.float64
    )


#: Source bands and receiver bands in each way two bands can meet.
BANDS: dict[str, tuple[list[Band], list[Band]]] = {
    "disjoint": ([(1.5e9, 1.0e6)], [(3.5e9, 1.0e6)]),
    "touching": ([(2.40e9, 20e6), (2.42e9, 20e6)], [(2.42e9, 20e6), (2.40e9, 20e6)]),
    "partial": ([(2.40e9, 20e6)], [(2.41e9, 20e6)]),
    "contained": ([(2.42e9, 40e6)], [(2.425e9, 10e6), (2.40e9, 20e6)]),
    "identical": ([(2.40e9, 20e6)], [(2.40e9, 20e6)]),
    "of no width": ([(2.40e9, 0.0)], [(2.42e9, 20e6)]),
}


def bands_of(relation: str, size: int) -> tuple[list[Band], list[Band]]:
    """``size`` source bands and ``size`` receiver bands in the given relation, cycled."""
    sources, receivers = BANDS[relation]
    return (
        [sources[index % len(sources)] for index in range(size)],
        [receivers[index % len(receivers)] for index in range(size)],
    )


#: Two sets of bands that meet one another in every way: disjoint, touching, partly, wholly.
SOURCE_BANDS: list[Band] = [
    (2.40e9, 20e6),
    (2.42e9, 40e6),
    (5.80e9, 20e6),
    (2.41e9, 10e6),
    (2.40e9, 0.0),
]
RECEIVER_BANDS: list[Band] = [
    (2.405e9, 10e6),
    (2.43e9, 30e6),
    (5.79e9, 30e6),
    (2.42e9, 20e6),
    (2.44e9, 5e6),
    (2.39e9, 10e6),
    (2.40e9, 20e6),
]


def band_of(sources: list[Band], receivers: list[Band]) -> BandOverlapResult:
    """The kernel's band overlaps between every source band and every receiver band, on NumPy."""
    return compute_band_overlap(
        [band[0] for band in sources],
        [band[1] for band in sources],
        [band[0] for band in receivers],
        [band[1] for band in receivers],
        backend=NUMPY,
    )


def shape_faults() -> list[tuple[str, str, npt.ArrayLike]]:
    """One wrong array for each argument of each kernel, on inputs that are otherwise sound."""
    return [
        ("pairwise_geometry", "source_positions_m", np.arange(3.0)),  # one flat triple
        ("pairwise_geometry", "source_positions_m", np.zeros((3, 2))),  # two axes, not three
        ("pairwise_geometry", "source_positions_m", np.zeros((3, 3, 1))),  # one axis too many
        ("pairwise_geometry", "receiver_positions_m", 1.0),  # a number, not positions
        ("compute_band_overlap", "src_bandwidths_hz", [20e6]),  # one width for two centres
        ("compute_band_overlap", "src_centers_hz", [[2.4e9], [5.8e9]]),
        ("compute_band_overlap", "dst_bandwidths_hz", [20e6, 40e6, 60e6]),
        ("compute_in_band_power_dbm", "tx_psd_dbm_hz", [-30.0]),  # one PSD for three sources
        ("compute_in_band_power_dbm", "tx_psd_dbm_hz", [[-30.0, -31.0, -32.0]]),
        ("compute_in_band_power_dbm", "overlap_hz", np.zeros((2, 3))),  # the two sides swapped
        ("compute_in_band_power_dbm", "rx_gain_db", [0.0, 0.0, 0.0]),
        ("coupling_prune_mask", "noise_dbm", [-100.0]),  # one noise for two receivers
        ("coupling_prune_mask", "candidate", np.ones((2, 3), dtype=np.bool_)),
        ("coupling_prune_mask", "distance_m", np.zeros((3, 2, 1))),
        ("coupling_prune_mask", "coupling_db", "lossless"),  # not numbers
    ]


def module_of(name: str, **attributes: Any) -> ModuleType:
    """A package or a submodule, with the attributes a stand-in for ``torch`` is asked for."""
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


# -- The references: the formulas in plain Python, and what the engine keeps --------------------


def assert_close(actual: npt.NDArray[Any], expected: npt.NDArray[Any], *, what: str) -> None:
    """``actual`` lies within the parity bound of ``expected``, in absolute terms."""
    np.testing.assert_allclose(actual, expected, rtol=0.0, atol=TOLERANCE, err_msg=what)


def scalar_geometry(
    sources: npt.ArrayLike, receivers: npt.ArrayLike
) -> tuple[npt.NDArray[Any], npt.NDArray[Any]]:
    """Offsets and distances pair by pair, as a textbook states them."""
    source_at = np.asarray(sources, dtype=np.float64).reshape(-1, 3).tolist()
    receiver_at = np.asarray(receivers, dtype=np.float64).reshape(-1, 3).tolist()
    offsets = np.zeros((len(source_at), len(receiver_at), 3), dtype=np.float64)
    distance_m = np.zeros(offsets.shape[:2], dtype=np.float64)
    for src, dst in np.ndindex(distance_m.shape):
        step = [receiver_at[dst][axis] - source_at[src][axis] for axis in range(3)]
        offsets[src, dst] = step
        distance_m[src, dst] = math.sqrt(step[0] ** 2 + step[1] ** 2 + step[2] ** 2)
    return offsets, distance_m


def scalar_band(
    sources: list[Band], receivers: list[Band]
) -> tuple[npt.NDArray[Any], npt.NDArray[Any], npt.NDArray[Any], npt.NDArray[Any]]:
    """The shared band pair by pair: the higher lower edge, the lower upper edge.

    Where those two meet, or the lower one is above the other, the bands share nothing.
    """
    shape = (len(sources), len(receivers))
    low_hz, high_hz, overlap_hz = (np.zeros(shape) for _ in range(3))
    overlapping = np.zeros(shape, dtype=np.bool_)
    for src, dst in np.ndindex(shape):
        low_hz[src, dst] = max(
            sources[src][0] - sources[src][1] / 2.0, receivers[dst][0] - receivers[dst][1] / 2.0
        )
        high_hz[src, dst] = min(
            sources[src][0] + sources[src][1] / 2.0, receivers[dst][0] + receivers[dst][1] / 2.0
        )
        overlapping[src, dst] = high_hz[src, dst] > low_hz[src, dst]
        if not overlapping[src, dst]:
            low_hz[src, dst] = high_hz[src, dst] = 0.0
        overlap_hz[src, dst] = high_hz[src, dst] - low_hz[src, dst]
    return low_hz, high_hz, overlap_hz, overlapping


def scalar_power(case: Case, src: int, dst: int) -> float:
    """The power one pair of ``case`` carries in its shared band, by the scalar formula."""
    overlap = float(case["overlap_hz"][src, dst])
    if overlap <= 0.0:
        return -math.inf
    return (
        float(case["tx_psd_dbm_hz"][src])
        + float(case["coupling_db"][src, dst])
        + float(case["rx_gain_db"][src, dst])
        + 10.0 * math.log10(overlap)
    )


def scalar_mask(
    case: Case,
    *,
    min_i_over_n_db: float,
    min_rx_interference_dbm: float | None = None,
    max_distance_m: float | None = None,
) -> npt.NDArray[np.bool_]:
    """Which pairs the pruning rules keep, decided one pair at a time."""
    keep = np.zeros(case["candidate"].shape, dtype=np.bool_)
    for src, dst in np.ndindex(keep.shape):
        power = scalar_power(case, src, dst)
        keep[src, dst] = (
            bool(case["candidate"][src, dst])
            and case["overlap_hz"][src, dst] > 0.0
            and power - float(case["noise_dbm"][dst]) >= min_i_over_n_db
            and (min_rx_interference_dbm is None or power >= min_rx_interference_dbm)
            and (max_distance_m is None or case["distance_m"][src, dst] <= max_distance_m)
        )
    return keep


def pruned(
    case: Case,
    *,
    min_i_over_n_db: float,
    min_rx_interference_dbm: float | None = None,
    max_distance_m: float | None = None,
) -> npt.NDArray[np.bool_]:
    """The kernel's pruning of ``case`` under the given thresholds, on NumPy.

    A threshold left out reaches the kernel as ``None``, which switches its rule off.
    """
    return coupling_prune_mask(
        case["candidate"],
        case["overlap_hz"],
        case["tx_psd_dbm_hz"],
        case["noise_dbm"],
        case["coupling_db"],
        case["rx_gain_db"],
        case["distance_m"],
        min_i_over_n_db=min_i_over_n_db,
        min_rx_interference_dbm=min_rx_interference_dbm,
        max_distance_m=max_distance_m,
        backend=NUMPY,
    )


def kernel_mask(case: Case, policy: InterferencePruningPolicy) -> npt.NDArray[np.bool_]:
    """The kernel's pruning of ``case`` under the three thresholds of an engine policy."""
    return pruned(
        case,
        min_i_over_n_db=policy.min_i_over_n_db,
        min_rx_interference_dbm=policy.min_rx_interference_dbm,
        max_distance_m=policy.max_distance_m,
    )


def snapshot_of(case: Case) -> CouplingSnapshot:
    """The engine's own view of a square case.

    Its snapshot has as many Radio Interfaces as the case has sources, and every band is exactly
    as wide as the pair's overlap.
    """
    count = len(case["tx_psd_dbm_hz"])
    return CouplingSnapshot(
        ids=tuple(f"iface:{index}:rf0" for index in range(count)),
        tx_psd_dbm_hz=case["tx_psd_dbm_hz"],
        noise_dbm=case["noise_dbm"],
        coupling_db=case["coupling_db"],
        rx_gain_db=case["rx_gain_db"],
        low_hz=np.zeros_like(case["overlap_hz"]),
        high_hz=case["overlap_hz"],
        distance_m=case["distance_m"],
        candidate=case["candidate"],
    )


def engine_mask(snapshot: CouplingSnapshot, policy: InterferencePruningPolicy) -> npt.NDArray[Any]:
    """What the engine's coupling graph keeps under ``policy``, as a matrix over the snapshot."""
    graph = InterferenceCouplingGraph()
    graph.rebuild(snapshot, policy)
    keep = np.zeros((len(snapshot.ids), len(snapshot.ids)), dtype=np.bool_)
    for edge in graph.edges():
        keep[snapshot.index_of(edge.src_id), snapshot.index_of(edge.dst_id)] = True
    return keep


def previous_offsets(sources: npt.ArrayLike, receivers: npt.ArrayLike) -> npt.NDArray[Any]:
    """The offsets ``ChannelAuthority`` computed by itself before the kernel existed."""
    source_at = np.asarray(sources, dtype=np.float64)
    receiver_at = np.asarray(receivers, dtype=np.float64)
    return receiver_at[None, :, :] - source_at[:, None, :]


def previous_band(centres: npt.ArrayLike, widths: npt.ArrayLike) -> tuple[npt.NDArray[Any], ...]:
    """The band overlaps ``ChannelAuthority`` computed by itself before the kernel existed."""
    centres = np.asarray(centres, dtype=np.float64)
    widths = np.asarray(widths, dtype=np.float64)
    lows, highs = centres - widths / 2.0, centres + widths / 2.0
    low_hz = np.maximum(lows[:, None], lows[None, :])
    high_hz = np.minimum(highs[:, None], highs[None, :])
    overlapping = high_hz > low_hz
    return (
        np.where(overlapping, low_hz, 0.0),
        np.where(overlapping, high_hz, 0.0),
        overlapping,
    )


def numpy_power(case: Case) -> npt.NDArray[Any]:
    """The in-band power by the formula the engine's pruning uses, in NumPy."""
    overlap = case["overlap_hz"]
    with np.errstate(divide="ignore", invalid="ignore"):
        summed = (
            case["tx_psd_dbm_hz"][:, None]
            + case["coupling_db"]
            + case["rx_gain_db"]
            + 10.0 * np.log10(np.where(overlap > 0.0, overlap, np.nan))
        )
    return np.where(overlap > 0.0, summed, -np.inf)


POLICIES = [
    InterferencePruningPolicy(),
    InterferencePruningPolicy(min_i_over_n_db=5.0),
    InterferencePruningPolicy(min_rx_interference_dbm=-85.0),
    InterferencePruningPolicy(max_distance_m=2500.0),
    InterferencePruningPolicy(
        min_i_over_n_db=-5.0, min_rx_interference_dbm=-90.0, max_distance_m=4000.0
    ),
]
POLICY_NAMES = [
    "defaults",
    "I/N of 5 dB",
    "a floor on received power",
    "a bound on distance",
    "all three",
]


# -- State ---------------------------------------------------------------------------------------


def test_state_well_formed_inputs_give_float64_and_bool_arrays_without_a_warning() -> None:
    case = coupling_case(seed=11, sources=7, receivers=5)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        geometry = pairwise_geometry(
            positions_of("scattered", 7, seed=3),
            positions_of("scattered", 5, seed=4),
            backend=NUMPY,
        )
        band = band_of(SOURCE_BANDS[:7], RECEIVER_BANDS[:5])
        power = compute_in_band_power_dbm(
            case["tx_psd_dbm_hz"],
            case["coupling_db"],
            case["rx_gain_db"],
            case["overlap_hz"],
            backend=NUMPY,
        )
        mask = pruned(case, min_i_over_n_db=-10.0)
    assert geometry.offsets_m.dtype == geometry.distance_m.dtype == np.float64
    assert np.isfinite(geometry.distance_m).all() and np.isfinite(geometry.offsets_m).all()
    assert band.low_hz.dtype == band.high_hz.dtype == band.overlap_hz.dtype == np.float64
    assert band.overlapping.dtype == mask.dtype == np.bool_
    assert power.dtype == np.float64
    shared = case["overlap_hz"] > 0.0
    assert np.isfinite(power[shared]).all() and np.isneginf(power[~shared]).all()


# -- Transitions ---------------------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("layout", ["the same point", "a line", "opposite ends", "scattered"])
def test_transitions_positions_in_every_layout_match_the_scalar_formula(
    layout: str, size: int
) -> None:
    sources = positions_of(layout, size)
    receivers = positions_of(layout, size, seed=1)
    geometry = pairwise_geometry(sources, receivers, backend=NUMPY)
    offsets, distance = scalar_geometry(sources, receivers)
    assert np.array_equal(geometry.offsets_m, offsets)
    assert_close(geometry.distance_m, distance, what="distance_m")
    assert np.isfinite(geometry.distance_m).all()
    if layout == "the same point":
        assert not geometry.offsets_m.any() and not geometry.distance_m.any()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("relation", list(BANDS))
def test_transitions_bands_in_every_relation_match_the_scalar_formula(
    relation: str, size: int
) -> None:
    sources, receivers = bands_of(relation, size)
    band = band_of(sources, receivers)
    low_hz, high_hz, overlap_hz, overlapping = scalar_band(sources, receivers)
    assert_close(band.low_hz, low_hz, what="low_hz")
    assert_close(band.high_hz, high_hz, what="high_hz")
    assert_close(band.overlap_hz, overlap_hz, what="overlap_hz")
    assert np.array_equal(band.overlapping, overlapping)
    assert np.array_equal(band.overlap_hz, band.high_hz - band.low_hz)
    assert (band.low_hz[~band.overlapping] == 0.0).all()
    assert (band.high_hz[~band.overlapping] == 0.0).all()


@pytest.mark.parametrize(
    ("source", "receiver"),
    [
        ((2.40e9, 20e6), (2.42e9, 20e6)),  # the source's upper edge is the receiver's lower edge
        ((2.42e9, 20e6), (2.40e9, 20e6)),  # and the other way round
        ((2.40e9, 0.0), (2.40e9, 20e6)),  # a source of no width, inside the receiver's band
        ((2.40e9, 20e6), (2.40e9, 0.0)),  # a receiver of no width
    ],
    ids=["source below", "source above", "source of no width", "receiver of no width"],
)
def test_transitions_bands_that_touch_or_have_no_width_share_nothing(
    source: Band, receiver: Band
) -> None:
    band = band_of([source], [receiver])
    assert band.overlapping.tolist() == [[False]]
    assert band.low_hz.tolist() == band.high_hz.tolist() == band.overlap_hz.tolist() == [[0.0]]
    power = compute_in_band_power_dbm([-30.0], [[-100.0]], [[10.0]], band.overlap_hz, backend=NUMPY)
    assert power.tolist() == [[-math.inf]]


@pytest.mark.parametrize("size", [1, 7, 64])
def test_transitions_negative_powers_match_the_scalar_formula(size: int) -> None:
    case = coupling_case(seed=4, sources=size, receivers=size)
    assert (case["tx_psd_dbm_hz"] < 0.0).all()
    assert (case["coupling_db"] < 0.0).all() and (case["noise_dbm"] < 0.0).all()
    power = compute_in_band_power_dbm(
        case["tx_psd_dbm_hz"],
        case["coupling_db"],
        case["rx_gain_db"],
        case["overlap_hz"],
        backend=NUMPY,
    )
    expected = np.asarray(
        [[scalar_power(case, src, dst) for dst in range(size)] for src in range(size)]
    )
    assert_close(power, expected, what="in-band power")
    assert np.array_equal(np.isneginf(power), case["overlap_hz"] <= 0.0)


@pytest.mark.parametrize("size", SIZES)
def test_transitions_every_threshold_setting_keeps_what_the_scalar_formula_keeps(size: int) -> None:
    case = coupling_case(seed=3, sources=size, receivers=size)
    settings: list[dict[str, float]] = [
        {"min_i_over_n_db": 0.0},
        {"min_i_over_n_db": -10.0},
        {"min_i_over_n_db": -10.0, "min_rx_interference_dbm": 0.0},
        {"min_i_over_n_db": -10.0, "min_rx_interference_dbm": -100.0},
        {"min_i_over_n_db": -10.0, "max_distance_m": 0.0},
        {"min_i_over_n_db": -10.0, "max_distance_m": 2500.0},
        {"min_i_over_n_db": -10.0, "min_rx_interference_dbm": -100.0, "max_distance_m": 2500.0},
    ]
    # Three settings sit exactly on a boundary: the pair they name is kept.
    shared = [
        pair for pair in np.ndindex(case["candidate"].shape) if case["overlap_hz"][pair] > 0.0
    ]
    if shared:
        src, dst = shared[0]
        power = scalar_power(case, src, dst)
        settings += [
            {"min_i_over_n_db": power - float(case["noise_dbm"][dst])},
            {"min_i_over_n_db": 0.0, "min_rx_interference_dbm": power},
            {"min_i_over_n_db": 0.0, "max_distance_m": float(case["distance_m"][src, dst])},
        ]
    for setting in settings:
        assert np.array_equal(pruned(case, **setting), scalar_mask(case, **setting)), setting


def test_transitions_a_512_by_512_matrix_matches_numpy_and_finishes_quickly() -> None:
    size = 512
    rng = np.random.default_rng(512)
    sources, receivers = rng.uniform(-2e3, 2e3, (size, 3)), rng.uniform(-2e3, 2e3, (size, 3))
    centres, widths = rng.uniform(1e9, 6e9, size), rng.uniform(1e6, 40e6, size)
    case = coupling_case(seed=512, sources=size, receivers=size)
    policy = InterferencePruningPolicy(
        min_i_over_n_db=-10.0, min_rx_interference_dbm=-100.0, max_distance_m=3000.0
    )
    started = time.perf_counter()
    geometry = pairwise_geometry(sources, receivers, backend=NUMPY)
    band = compute_band_overlap(centres, widths, centres, widths, backend=NUMPY)
    power = compute_in_band_power_dbm(
        case["tx_psd_dbm_hz"],
        case["coupling_db"],
        case["rx_gain_db"],
        case["overlap_hz"],
        backend=NUMPY,
    )
    mask = kernel_mask(case, policy)
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, f"four kernels on {size * size:,} pairs took {elapsed:.3f} s"

    offsets = previous_offsets(sources, receivers)
    assert np.array_equal(geometry.offsets_m, offsets)
    assert_close(geometry.distance_m, np.linalg.norm(offsets, axis=-1), what="distance_m")
    low_hz, high_hz, overlapping = previous_band(centres, widths)
    assert_close(band.low_hz, low_hz, what="low_hz")
    assert_close(band.high_hz, high_hz, what="high_hz")
    assert_close(band.overlap_hz, high_hz - low_hz, what="overlap_hz")
    assert np.array_equal(band.overlapping, overlapping)
    assert_close(power, numpy_power(case), what="in-band power")
    assert np.array_equal(mask, engine_mask(snapshot_of(case), policy))
    assert 0 < int(mask.sum()) < mask.size


# -- Preconditions and refusal -------------------------------------------------------------------


@pytest.mark.parametrize("case", shape_faults(), ids=lambda case: f"{case[0]}[{case[1]}]")
def test_refusal_an_array_of_the_wrong_shape_is_refused(
    case: tuple[str, str, npt.ArrayLike],
) -> None:
    kind, field, wrong = case
    with pytest.raises(SchemaValidationError) as refused:
        run_kernel(kind, {**valid_arguments()[kind], field: wrong}, NUMPY)
    assert refused.value.http_status == 400
    assert refused.value.details["field"] == field


@pytest.mark.parametrize("field", ["src_bandwidths_hz", "dst_bandwidths_hz"])
@pytest.mark.parametrize("width", [-1.0, -20e6, math.nan], ids=["-1 Hz", "-20 MHz", "nan"])
def test_refusal_a_bandwidth_that_is_negative_or_nan_is_refused(field: str, width: float) -> None:
    arguments = {**valid_arguments()["compute_band_overlap"], field: [width, 40e6]}
    with pytest.raises(SchemaValidationError) as refused:
        compute_band_overlap(**arguments, backend=NUMPY)
    assert refused.value.http_status == 400
    assert refused.value.details["field"] == field


#: A threshold no caller can mean: not a number at all, or a bound on distance that is negative.
UNUSABLE_THRESHOLDS = [
    ("min_i_over_n_db", math.nan),
    ("min_i_over_n_db", math.inf),
    ("min_i_over_n_db", -math.inf),
    ("min_rx_interference_dbm", math.nan),
    ("min_rx_interference_dbm", math.inf),
    ("max_distance_m", math.nan),
    ("max_distance_m", math.inf),
    ("max_distance_m", -1.0),
]


@pytest.mark.parametrize("case", UNUSABLE_THRESHOLDS, ids=lambda case: f"{case[0]}={case[1]}")
def test_refusal_a_threshold_that_is_not_a_usable_number_is_refused(
    case: tuple[str, float],
) -> None:
    field, bad = case
    thresholds = {"min_i_over_n_db": -10.0, field: bad}  # every other threshold is sound
    with pytest.raises(SchemaValidationError) as refused:
        pruned(coupling_case(seed=2, sources=3, receivers=2), **thresholds)
    assert refused.value.http_status == 400
    assert refused.value.details["field"] == field


def test_refusal_leaves_the_caller_s_arrays_as_they_were() -> None:
    case = coupling_case(seed=6, sources=4, receivers=4)
    before = {name: value.copy() for name, value in case.items()}
    positions = positions_of("scattered", 4, seed=6)
    positions_before = positions.copy()
    # Read-only arrays, as a Materialized IR hands over: any write to them would raise.
    for value in (positions, *case.values()):
        value.flags.writeable = False
    with pytest.raises(SchemaValidationError):
        pruned(case, min_i_over_n_db=math.nan)
    with pytest.raises(SchemaValidationError):
        pruned(case, min_i_over_n_db=-10.0, max_distance_m=-1.0)
    with pytest.raises(SchemaValidationError):
        coupling_prune_mask(
            case["candidate"],
            case["overlap_hz"],
            case["tx_psd_dbm_hz"],
            [-100.0],
            case["coupling_db"],
            case["rx_gain_db"],
            case["distance_m"],
            min_i_over_n_db=-10.0,
            backend=NUMPY,
        )
    pruned(case, min_i_over_n_db=-10.0)
    compute_in_band_power_dbm(
        case["tx_psd_dbm_hz"],
        case["coupling_db"],
        case["rx_gain_db"],
        case["overlap_hz"],
        backend=NUMPY,
    )
    pairwise_geometry(positions, positions, backend=NUMPY)
    for name, value in case.items():
        assert np.array_equal(value, before[name]), name
    assert np.array_equal(positions, positions_before)


# -- Postconditions ------------------------------------------------------------------------------


@pytest.mark.parametrize(("sources", "receivers"), [(0, 0), (0, 3), (3, 0)])
def test_postconditions_no_sources_or_no_receivers_give_empty_arrays_of_the_right_shape(
    sources: int, receivers: int
) -> None:
    shape = (sources, receivers)
    case = coupling_case(seed=1, sources=sources, receivers=receivers)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        geometry = pairwise_geometry(
            np.empty((sources, 3)), np.empty((receivers, 3)), backend=NUMPY
        )
        band = compute_band_overlap(
            np.full(sources, 2.4e9),
            np.full(sources, 20e6),
            np.full(receivers, 2.4e9),
            np.full(receivers, 20e6),
            backend=NUMPY,
        )
        power = compute_in_band_power_dbm(
            case["tx_psd_dbm_hz"],
            case["coupling_db"],
            case["rx_gain_db"],
            case["overlap_hz"],
            backend=NUMPY,
        )
        mask = pruned(case, min_i_over_n_db=-10.0)
    assert geometry.offsets_m.shape == (*shape, 3) and geometry.distance_m.shape == shape
    assert band.low_hz.shape == band.high_hz.shape == band.overlap_hz.shape == shape
    assert band.overlapping.shape == power.shape == mask.shape == shape
    floats = (
        geometry.offsets_m,
        geometry.distance_m,
        band.low_hz,
        band.high_hz,
        band.overlap_hz,
        power,
    )
    assert all(array.dtype == np.float64 for array in floats)
    assert band.overlapping.dtype == mask.dtype == np.bool_


def test_postconditions_every_pair_without_a_shared_band_is_a_hole() -> None:
    band = band_of(RECEIVER_BANDS, SOURCE_BANDS)
    assert band.low_hz.shape == band.high_hz.shape == band.overlap_hz.shape == (7, 5)
    assert band.overlapping.shape == (7, 5)
    assert band.overlapping.any() and not band.overlapping.all()
    assert np.array_equal(band.overlapping, band.overlap_hz > 0.0)
    assert (band.low_hz[~band.overlapping] == 0.0).all()
    assert (band.high_hz[~band.overlapping] == 0.0).all()
    overlap_hz = np.where(band.overlapping, band.overlap_hz, -1.0)  # a width below zero, as well
    case = coupling_case(seed=12, sources=7, receivers=5)
    power = compute_in_band_power_dbm(
        case["tx_psd_dbm_hz"], case["coupling_db"], case["rx_gain_db"], overlap_hz, backend=NUMPY
    )
    assert power.shape == (7, 5)
    assert np.isneginf(power[~band.overlapping]).all()
    assert np.isfinite(power[band.overlapping]).all()
    mask = coupling_prune_mask(
        case["candidate"],
        overlap_hz,
        case["tx_psd_dbm_hz"],
        case["noise_dbm"],
        case["coupling_db"],
        case["rx_gain_db"],
        case["distance_m"],
        min_i_over_n_db=-1e300,
        backend=NUMPY,
    )
    assert mask.shape == (7, 5) and mask.dtype == np.bool_
    assert not mask[~band.overlapping].any()


# -- Invariants ----------------------------------------------------------------------------------


def test_invariant_swapping_sources_and_receivers_transposes_every_result() -> None:
    rng = np.random.default_rng(9)
    east, west = rng.uniform(-4e3, 4e3, (5, 3)), rng.uniform(-4e3, 4e3, (7, 3))
    here = pairwise_geometry(east, west, backend=NUMPY)
    there = pairwise_geometry(west, east, backend=NUMPY)
    assert np.array_equal(here.distance_m, there.distance_m.T)
    assert np.array_equal(here.offsets_m, -there.offsets_m.transpose(1, 0, 2))
    here_band, there_band = (
        band_of(SOURCE_BANDS, RECEIVER_BANDS),
        band_of(RECEIVER_BANDS, SOURCE_BANDS),
    )
    assert here_band.overlap_hz.shape == (5, 7)
    assert np.array_equal(here_band.overlap_hz, there_band.overlap_hz.T)
    assert np.array_equal(here_band.low_hz, there_band.low_hz.T)
    assert np.array_equal(here_band.high_hz, there_band.high_hz.T)
    assert np.array_equal(here_band.overlapping, there_band.overlapping.T)


@pytest.mark.parametrize("policy", POLICIES, ids=POLICY_NAMES)
@pytest.mark.parametrize("size", [1, 7, 64])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_invariant_the_pruning_mask_is_what_the_engine_graph_keeps(
    seed: int, size: int, policy: InterferencePruningPolicy
) -> None:
    case = coupling_case(seed, size, size)
    mask = kernel_mask(case, policy)
    assert np.array_equal(mask, engine_mask(snapshot_of(case), policy))
    assert np.array_equal(
        mask,
        scalar_mask(
            case,
            min_i_over_n_db=policy.min_i_over_n_db,
            min_rx_interference_dbm=policy.min_rx_interference_dbm,
            max_distance_m=policy.max_distance_m,
        ),
    )
    if size == 64:
        assert 0 < int(mask.sum()) < mask.size, "the policy neither keeps nor drops everything"


def test_invariant_tightening_a_rule_only_ever_drops_pairs() -> None:
    case = coupling_case(seed=5, sources=64, receivers=64)

    def kept(setting: Mapping[str, float]) -> set[tuple[int, int]]:
        mask = pruned(case, **setting)
        rows, columns = (indices.tolist() for indices in np.nonzero(mask))
        return set(zip(rows, columns, strict=True))

    loose = kept({"min_i_over_n_db": -1e9})
    # Each pair is a looser setting and a tighter one. A threshold left out is a rule switched off.
    rules: list[tuple[dict[str, float], dict[str, float]]] = [
        ({"min_i_over_n_db": -10.0}, {"min_i_over_n_db": 0.0}),
        (
            {"min_i_over_n_db": -10.0},
            {"min_i_over_n_db": -10.0, "min_rx_interference_dbm": -100.0},
        ),
        (
            {"min_i_over_n_db": -10.0, "min_rx_interference_dbm": -100.0},
            {"min_i_over_n_db": -10.0, "min_rx_interference_dbm": -80.0},
        ),
        ({"min_i_over_n_db": -10.0}, {"min_i_over_n_db": -10.0, "max_distance_m": 4000.0}),
        (
            {"min_i_over_n_db": -10.0, "max_distance_m": 4000.0},
            {"min_i_over_n_db": -10.0, "max_distance_m": 1500.0},
        ),
    ]
    for looser, tighter in rules:
        before, after = kept(looser), kept(tighter)
        assert after < before, (looser, tighter)  # the tighter rule drops something, and adds none
        assert before <= loose, looser  # and no rule keeps a pair that no rule keeps


def test_invariant_a_rule_keeps_its_boundary_and_drops_what_lies_just_beyond_it() -> None:
    case = exact_case()
    everything, nothing = np.ones((2, 3), dtype=np.bool_), np.zeros((2, 3), dtype=np.bool_)

    # Every ``I/N`` is exactly 70 dB, and every in-band power exactly -30 dBm.
    assert np.array_equal(pruned(case, min_i_over_n_db=70.0), everything)
    just_above = np.nextafter(70.0, math.inf)
    assert np.array_equal(pruned(case, min_i_over_n_db=just_above), nothing)
    at_floor = pruned(case, min_i_over_n_db=70.0, min_rx_interference_dbm=-30.0)
    assert np.array_equal(at_floor, everything)
    just_above_floor = np.nextafter(-30.0, math.inf)
    too_high = pruned(case, min_i_over_n_db=70.0, min_rx_interference_dbm=just_above_floor)
    assert np.array_equal(too_high, nothing)
    # The distances are exactly 3 m, 5 m and 6 m.
    within = pruned(case, min_i_over_n_db=70.0, max_distance_m=5.0)
    assert within.tolist() == [
        [True, True, False],
        [True, True, False],
    ]
    just_below = np.nextafter(5.0, 0.0)
    too_short = pruned(case, min_i_over_n_db=70.0, max_distance_m=just_below)
    assert too_short.tolist() == [
        [True, False, False],
        [False, True, False],
    ]
    corners = [[0.0, 0.0, 0.0]], [[3.0, 4.0, 0.0]]  # a 3-4-5 triangle: exactly 5 m apart
    assert pairwise_geometry(*corners, backend=NUMPY).distance_m.tolist() == [[5.0]]


def test_invariant_a_pair_that_is_no_candidate_is_pruned_however_strong_it_is() -> None:
    case = exact_case()
    case["tx_psd_dbm_hz"] = np.full(2, 300.0)  # an ``I/N`` of exactly 400 dB: as strong as can be
    case["candidate"][:] = True
    case["candidate"][0, 0] = False
    assert pruned(case, min_i_over_n_db=400.0).tolist() == [
        [False, True, True],
        [True, True, True],
    ]


def test_invariant_a_pair_without_a_finite_coupling_is_pruned_at_any_threshold() -> None:
    case = coupling_case(seed=8, sources=4, receivers=4)
    case["candidate"][:] = True
    shared = [
        pair for pair in np.ndindex(case["overlap_hz"].shape) if case["overlap_hz"][pair] > 0.0
    ]
    silenced, lost = shared[0], shared[1]  # two pairs that do share a band
    case["coupling_db"][silenced] = -math.inf
    case["coupling_db"][lost] = math.nan
    policy = InterferencePruningPolicy(min_i_over_n_db=-1e300)
    mask = kernel_mask(case, policy)
    assert not mask[silenced] and not mask[lost]
    assert int(mask.sum()) == len(shared) - 2
    assert np.array_equal(mask, engine_mask(snapshot_of(case), policy))
    power = compute_in_band_power_dbm(
        case["tx_psd_dbm_hz"],
        case["coupling_db"],
        case["rx_gain_db"],
        case["overlap_hz"],
        backend=NUMPY,
    )
    assert power[silenced] == -math.inf and math.isnan(power[lost])


# -- ADR-0004: the pruning reads physics alone ---------------------------------------------------


def test_adr_0004_the_pruning_reads_no_logical_link_graph_and_keeps_unlinked_interferers(
    engine: ReferenceDiscreteEventAdapter,
) -> None:
    names = inspect.signature(coupling_prune_mask).parameters
    assert not any("link" in name or "graph" in name or "logical" in name for name in names)
    world = world_of(engine)
    snapshot = world.channel.coupling_snapshot()
    policy = world.scenario.interference_pruning
    mask = coupling_prune_mask(
        snapshot.candidate,
        snapshot.overlap_hz,
        snapshot.tx_psd_dbm_hz,
        snapshot.noise_dbm,
        snapshot.coupling_db,
        snapshot.rx_gain_db,
        snapshot.distance_m,
        min_i_over_n_db=policy.min_i_over_n_db,
        backend=NUMPY,
    )
    assert np.array_equal(mask, engine_mask(snapshot, policy))
    nodes = [item.node.node_id for item in world.interfaces]
    rows, columns = (indices.tolist() for indices in np.nonzero(mask))
    kept = [(nodes[src], nodes[dst]) for src, dst in zip(rows, columns, strict=True)]

    def joined(source: str, receiver: str) -> bool:
        return bool(
            world.logical.links_to(source, receiver) or world.logical.links_to(receiver, source)
        )

    assert kept, "the scenario couples nobody"
    assert [pair for pair in kept if not joined(*pair)], (
        "every interferer is linked to its receiver"
    )


# -- The compute backend -------------------------------------------------------------------------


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


@pytest.mark.parametrize("kind", KERNEL_NAMES)
@pytest.mark.parametrize("backend", PYTORCH, ids=lambda backend: backend.backend_kind)
def test_backend_a_pytorch_compute_backend_without_pytorch_refuses_to_compute(
    without_torch: None, backend: ComputeBackend, kind: str
) -> None:
    arguments = valid_arguments()[kind]
    assert run_kernel(kind, arguments, NUMPY) is not None  # the inputs are sound
    with pytest.raises(EngineUnavailableError) as refused:
        run_kernel(kind, arguments, backend)
    assert refused.value.http_status == 503


@pytest.mark.parametrize("kind", KERNEL_NAMES)
def test_backend_cuda_without_a_cuda_device_refuses_to_compute(
    torch_without_cuda: None, kind: str
) -> None:
    with pytest.raises(EngineUnavailableError) as refused:
        run_kernel(kind, valid_arguments()[kind], backend_of("cuda", "cuda:0"))
    assert refused.value.http_status == 503


@pytest.mark.parametrize("kind", KERNEL_NAMES)
def test_backend_left_unset_the_host_s_compute_backend_gives_the_numpy_numbers(
    without_torch: None, kind: str
) -> None:
    arguments = valid_arguments()[kind]
    assert np.array_equal(run_kernel(kind, arguments, None), run_kernel(kind, arguments, NUMPY))


@pytest.mark.parametrize("backend", PYTORCH, ids=lambda backend: backend.backend_kind)
def test_backend_pytorch_gives_the_numpy_numbers_where_pytorch_is_installed(
    backend: ComputeBackend,
) -> None:
    """Runs where PyTorch is installed.

    It covers PyTorch's CPU compute backend, and its CUDA one where the host has NVIDIA CUDA.
    """
    torch = pytest.importorskip("torch")
    if backend.backend_kind == "cuda" and not torch.cuda.is_available():
        pytest.skip("NVIDIA CUDA is not available on this host")
    for kind in KERNEL_NAMES:
        arguments = valid_arguments()[kind]
        assert_close(
            run_kernel(kind, arguments, backend), run_kernel(kind, arguments, NUMPY), what=kind
        )


# -- The reference engine's wiring ---------------------------------------------------------------


#: The nodes of ``ground_scenario``: where each stands, its band, and whether its antenna points.
GROUND_NODES: list[tuple[str, tuple[float, float, float], Band, bool]] = [
    ("a", (0.0, 0.0, 1.5), (2.40e9, 20e6), True),  # [2.39, 2.41] GHz, a directional antenna
    ("b", (60.0, 0.0, 1.5), (2.42e9, 20e6), False),  # [2.41, 2.43] GHz: touches the band of a
    ("c", (0.0, 80.0, 3.0), (2.42e9, 40e6), False),  # [2.40, 2.44] GHz: overlaps a, holds b's band
    ("d", (-30.0, 40.0, 2.0), (5.80e9, 20e6), False),  # [5.79, 5.81] GHz: a band of its own
    ("e", (0.0, 0.0, 1.5), (2.40e9, 20e6), False),  # stands where a stands
]


def ground_scenario() -> ScenarioSpec:
    """Five static nodes on the ground over four bands, joined by a single ``Logical Link``, a -> b.

    Only ``a`` has a directional antenna, so what it sends and what is sent to it depend on the
    direction of every offset, and not only on its length.
    """

    def model(model_type: str, **params: float) -> ModelSpecRef:
        return ModelSpecRef(type=model_type, version="1.0.0", params=params)

    def profile(node: str, band: Band, directional: bool) -> NodeProfile:
        centre, width = band
        return NodeProfile(
            profile_id=node,
            role=NodeRole.TERMINAL,
            mobility=model("mob.static.v1"),
            interfaces=(
                RadioInterfaceSpec(
                    interface_id="rf0",
                    band_center_hz=centre,
                    bandwidth_hz=width,
                    tx_power_dbm=20.0,
                    antenna=(
                        model("ant.directional.v1", pointing_az_deg=45.0)
                        if directional
                        else model("ant.isotropic.v1")
                    ),
                    protocol_stack=model("mac.tdma.v1", frame_duration_s=0.05, slots_per_frame=10),
                    channel_mode=ChannelAuthorityMode.PHYSICAL_MODEL,
                ),
            ),
        )

    return ScenarioSpec(
        scenario_id="coupling-kernel",
        duration_s=1.0,
        preset_refs=(),
        environment=EnvironmentSpec(propagation=model("prop.log_distance.v1", exponent=3.0)),
        node_profiles={
            node: profile(node, band, directional) for node, _, band, directional in GROUND_NODES
        },
        nodes={
            node: HeterogeneousNodeSpec(node_id=node, profile_id=node, position_m=position)
            for node, position, _, _ in GROUND_NODES
        },
        logical_links={
            "a>b": LogicalLinkSpec(
                link_id="a>b",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
                link_role=LinkRole.ACCESS,
            )
        },
        traffic_flows={},
        jammers={},
        interference_pruning=InterferencePruningPolicy(),
        data_bindings=(),
        plugin_bindings={},
        base_seed=42,
    )


@pytest.fixture(scope="module")
def engine() -> Iterator[ReferenceDiscreteEventAdapter]:
    """The reference engine, prepared for ``ground_scenario`` and standing at ``t = 0``."""
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(
        compile_scenario(ground_scenario(), reference_capability_manifest(), plugins={}), {}, 42
    )
    try:
        yield adapter
    finally:
        adapter.close()


def world_of(engine: ReferenceDiscreteEventAdapter) -> SimulationWorld:
    """The world the engine prepared. It keeps its world to itself; no public reader exists."""
    return engine._require_world()


def test_channel_authority_coupling_snapshot_is_bit_compatible_with_the_formulas_it_replaced(
    engine: ReferenceDiscreteEventAdapter,
) -> None:
    world = world_of(engine)
    snapshot = ChannelAuthority(world, backend=NUMPY).coupling_snapshot()
    positions = world.interface_positions()
    offsets = previous_offsets(positions, positions)
    assert np.array_equal(snapshot.distance_m, np.linalg.norm(offsets, axis=-1))
    centres = np.asarray([item.center_freq_hz for item in world.interfaces], dtype=np.float64)
    widths = np.asarray([item.bandwidth_hz for item in world.interfaces], dtype=np.float64)
    low_hz, high_hz, _ = previous_band(centres, widths)
    assert np.array_equal(snapshot.low_hz, low_hz)
    assert np.array_equal(snapshot.high_hz, high_hz)
    a, e = (snapshot.ids.index(f"iface:{node}:rf0") for node in "ae")
    assert snapshot.distance_m[a, e] == snapshot.distance_m[e, a] == 0.0
    gains = np.zeros_like(snapshot.distance_m)
    for row, interface in enumerate(world.interfaces):
        if not isinstance(interface.antenna, IsotropicAntenna):
            gains[row] = interface.antenna.gain_db(
                interface.pointing_az_deg,
                interface.pointing_el_deg,
                unit_vectors_rows(offsets[row]),
            )
    assert np.ptp(gains) > 1.0, "a directional antenna makes a gain depend on the direction"
    assert np.array_equal(snapshot.rx_gain_db, gains.T)


@pytest.mark.parametrize("injected", [True, False], ids=["numpy backend given", "none given"])
def test_channel_authority_hands_its_compute_backend_to_both_kernels(
    monkeypatch: pytest.MonkeyPatch,
    engine: ReferenceDiscreteEventAdapter,
    injected: bool,
) -> None:
    handed: list[ComputeBackend | None] = []

    def recording(kernel: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, backend: ComputeBackend | None) -> Any:
            handed.append(backend)
            return kernel(*args, backend=backend)

        return call

    for name in ("pairwise_geometry", "compute_band_overlap"):
        monkeypatch.setattr(channel_module, name, recording(getattr(channel_module, name)))
    ChannelAuthority(world_of(engine), backend=NUMPY if injected else None).coupling_snapshot()
    assert len(handed) == 2
    if injected:
        assert handed == [NUMPY, NUMPY]
    else:
        assert all(isinstance(item, ComputeBackend) for item in handed)
