"""``prop.doppler_fast_fading.v1``: Doppler shift and deterministic fast fading (seams S1 and S2).

The fading is read from the packets themselves. Each packet's received power is compared with the
large-scale log-distance budget at the instant it was sent, worked out by hand; what is left is the
fast fading. It is deterministic, so every threshold below is met by the same margins every time.
"""

from __future__ import annotations

import ast
import math
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, log_distance_path_loss_db, value_of

from wsim.engine_ref import ReferenceDiscreteEventAdapter

from .support import SHORT_PACKET_BYTES, access_profile, drive, prepared, two_cell_scenario, view_of

FREQUENCY_HZ = 2.4e9
SPEED_OF_LIGHT_MPS = 299_792_458.0
STATION_POWER_DBM = 30.0
#: Airtime of a 64-byte packet at MCS 0 under the built-in PHY.
AIRTIME_S = (24 + 64) * 8 / 1e6
#: A two-slot frame: one transmit opportunity every 2 ms, so a run gives many samples.
FAST_SLOT = {"frame_duration_s": 0.002, "slots_per_frame": 2}
FADE = "prop.doppler_fast_fading.v1"
ENGINE_SOURCES = sorted(
    [
        *Path(__file__).resolve().parents[2].glob("wsim/engine_ref/*.py"),
        *Path(__file__).resolve().parents[2].glob("plugins_examples/handover_a3.py"),
        *Path(__file__).resolve().parents[2].glob("plugins_examples/geometry_propagation.py"),
        *Path(__file__).resolve().parents[2].glob("plugins_examples/sionna_rt_adapter.py"),
    ]
)


def fading_run(
    *, speed_mps: float, seed: int = 42, duration_s: float = 0.4, **fading: Any
) -> ReferenceDiscreteEventAdapter:
    """A run in which ``a`` drives towards ``b`` from 300 m away at ``speed_mps``, finished."""
    builder = ScenarioBuilder("fading", duration_s=duration_s)
    builder.with_propagation(FADE, **fading)
    builder.with_profiles(
        access_profile(
            "mover",
            mobility="mob.linear.v1",
            mobility_params={"velocity_mps": [speed_mps, 0.0, 0.0]},
            stack_params=FAST_SLOT,
        ),
        access_profile("listener", stack_params=FAST_SLOT),
    )
    builder.with_node("a", "mover", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "listener", position=(300.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=500.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    adapter = prepared(builder.build(), seed=seed)
    drive(adapter, duration_s)
    return adapter


def fading_losses(
    *, speed_mps: float, seed: int = 42, duration_s: float = 0.4, **fading: Any
) -> list[float]:
    """The fast-fading loss, in dB, of every packet of a :func:`fading_run`."""
    adapter = fading_run(speed_mps=speed_mps, seed=seed, duration_s=duration_s, **fading)
    return residuals_of(adapter, speed_mps=speed_mps)


def residuals_of(adapter: ReferenceDiscreteEventAdapter, *, speed_mps: float) -> list[float]:
    """The fast-fading loss of every packet: the large-scale log-distance budget (exponent 3.0)
    at the distance the packet was sent over, less the power it arrived with. Positive is a
    loss; negative, the paths adding constructively."""
    residuals = []
    for record in adapter.collect_results().packet_records:
        sent_at_s = record.sim_time_s - AIRTIME_S
        distance_m = 300.0 - speed_mps * sent_at_s
        budget = STATION_POWER_DBM - log_distance_path_loss_db(distance_m, FREQUENCY_HZ)
        residuals.append(budget - value_of(record, "rx_power_dbm"))
    return residuals


def mean_step(values: list[float]) -> float:
    """How much the value moves between one sample and the next, on average."""
    steps = [abs(later - earlier) for earlier, later in zip(values, values[1:], strict=False)]
    return sum(steps) / len(steps)


def mean_power_gain(losses: list[float]) -> float:
    """Mean power of the fading as a ratio: 1 when it neither adds nor removes power on average."""
    return sum(10.0 ** (-loss / 10.0) for loss in losses) / len(losses)


def test_a_faster_link_fades_faster() -> None:
    slow = fading_losses(speed_mps=0.3)
    fast = fading_losses(speed_mps=300.0)

    assert len(fast) > 150
    assert mean_step(slow) < 0.05  # nearly the same fade from one packet to the next
    assert mean_step(fast) > 0.5  # another fade altogether 2 ms later
    assert mean_step(fast) > 20.0 * mean_step(slow)


def test_a_station_reported_a_larger_doppler_shift_to_a_faster_terminal() -> None:
    driving = view_of(
        prepared(two_cell_scenario(policy=False, traffic=False, speed_mps=40.0, propagation=FADE)),
        "ue",
    ).extra
    racing = view_of(
        prepared(two_cell_scenario(policy=False, traffic=False, speed_mps=120.0, propagation=FADE)),
        "ue",
    ).extra

    expected = 120.0 * FREQUENCY_HZ / SPEED_OF_LIGHT_MPS
    assert set(racing["neighbor_doppler_hz"]) == {"bs1", "bs2", "g0"}
    assert list(racing["neighbor_doppler_hz"].values()) == pytest.approx([expected] * 3, rel=1e-12)
    for station in ("bs1", "bs2", "g0"):
        assert racing["neighbor_doppler_hz"][station] == pytest.approx(
            3.0 * driving["neighbor_doppler_hz"][station], rel=1e-12
        )


def test_the_same_seed_gives_bit_identical_packets_and_events_and_another_seed_another_fading() -> (
    None
):
    def run(seed: int) -> tuple[Any, list[tuple[float, str]], dict[str, float]]:
        adapter = fading_run(speed_mps=60.0, seed=seed)
        heard = view_of(
            prepared(
                two_cell_scenario(policy=False, traffic=False, speed_mps=40.0, propagation=FADE),
                seed=seed,
            ),
            "ue",
        ).extra["neighbor_rsrp_dbm"]
        return (
            adapter.collect_results().packet_records,
            [(event.sim_time_s, event.event_kind) for event in adapter.collect_trace_events()],
            heard,
        )

    first_packets, first_events, first_heard = run(7)
    again_packets, again_events, again_heard = run(7)
    other_packets, other_events, other_heard = run(8)

    assert again_packets == first_packets and again_events == first_events
    assert again_heard == first_heard
    # The seed moves nothing but the fading; a fade that loses a packet brings a retransmission.
    assert [record.rx_power_dbm for record in other_packets] != [
        record.rx_power_dbm for record in first_packets
    ]
    assert other_heard != first_heard


def packets_of_a_run(seed: int) -> Any:
    builder = ScenarioBuilder("seeded", duration_s=0.3)
    builder.with_propagation(FADE)
    builder.with_profiles(
        access_profile(
            "mover",
            mobility="mob.linear.v1",
            mobility_params={"velocity_mps": [60.0, 0.0, 0.0]},
            stack_params=FAST_SLOT,
        ),
        access_profile("listener", stack_params=FAST_SLOT),
    )
    builder.with_node("a", "mover", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "listener", position=(200.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=500.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    adapter = prepared(builder.build(), seed=seed)
    drive(adapter, 0.3)
    return adapter.collect_results().packet_records


def test_two_separately_prepared_engines_fade_alike_for_one_seed() -> None:
    first = packets_of_a_run(3)
    second = packets_of_a_run(3)
    other = packets_of_a_run(4)

    assert second == first
    assert [record.rx_power_dbm for record in other] != [record.rx_power_dbm for record in first]


def test_the_fading_of_a_link_belongs_to_that_link_and_to_its_direction() -> None:
    builder = ScenarioBuilder("both-ways", duration_s=0.2)
    builder.with_propagation(FADE)
    builder.with_profiles(
        access_profile("left", stack_params=FAST_SLOT),
        access_profile("right", stack_params=FAST_SLOT),
    )
    builder.with_node("a", "left", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "right", position=(120.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_link("b", "rf0", "a", "rf0")
    builder.with_flow("ab", "a", "b", rate_pps=400.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.with_flow("ba", "b", "a", rate_pps=400.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    adapter = prepared(builder.build())
    drive(adapter, 0.2)
    records = adapter.collect_results().packet_records

    forward = {value_of(record, "rx_power_dbm") for record in records if record.src_node_id == "a"}
    backward = {value_of(record, "rx_power_dbm") for record in records if record.src_node_id == "b"}

    # Nothing moves, so each direction keeps one fade; the two are keyed by their own endpoints.
    assert len(forward) == 1 and len(backward) == 1
    assert abs(next(iter(forward)) - next(iter(backward))) > 0.01
    budget = STATION_POWER_DBM - log_distance_path_loss_db(120.0, FREQUENCY_HZ)
    assert abs(next(iter(forward)) - budget) > 0.01
    assert abs(next(iter(backward)) - budget) > 0.01


def test_the_fading_neither_adds_nor_removes_power_on_average() -> None:
    rayleigh = fading_losses(speed_mps=300.0, k_factor_db=-30.0)
    rician = fading_losses(speed_mps=300.0, k_factor_db=6.0)

    assert mean_power_gain(rayleigh) == pytest.approx(1.0, abs=0.25)
    assert mean_power_gain(rician) == pytest.approx(1.0, abs=0.1)


def test_at_minus_thirty_db_the_fading_is_rayleigh_and_deeper_than_under_a_line_of_sight() -> None:
    rayleigh = fading_losses(speed_mps=300.0, k_factor_db=-30.0)
    also_rayleigh = fading_losses(speed_mps=300.0, k_factor_db=-40.0)
    rician = fading_losses(speed_mps=300.0, k_factor_db=6.0)

    assert rayleigh == also_rayleigh

    def deeper_than(losses: list[float], depth_db: float) -> int:
        return sum(1 for loss in losses if loss > depth_db)

    # With no line-of-sight component to catch it, a fade goes deep: far more often than under a
    # line of sight six times as strong as the scattering, which carries the signal through.
    assert deeper_than(rayleigh, 15.0) >= 1
    assert deeper_than(rayleigh, 6.0) > 5 * deeper_than(rician, 6.0)
    assert deeper_than(rayleigh, 6.0) > 0.1 * len(rayleigh)


def test_the_coherence_scale_stretches_the_time_a_fade_lasts() -> None:
    quick = fading_losses(speed_mps=300.0)
    stretched = fading_losses(speed_mps=300.0, coherence_scale=1000.0)

    assert mean_step(stretched) < 0.05 * mean_step(quick)
    assert mean_step(stretched) < 0.05


def test_the_fading_model_keeps_the_path_loss_exponent_it_is_given() -> None:
    # The same seed gives the same fade; only the large-scale budget changes with the exponent.
    under_two = residuals_of(fading_run(speed_mps=0.0, exponent=2.0, seed=1), speed_mps=0.0)
    under_three = residuals_of(fading_run(speed_mps=0.0, exponent=3.0, seed=1), speed_mps=0.0)

    assert len(set(under_two)) == 1 and len(set(under_three)) == 1
    assert under_three[0] - under_two[0] == pytest.approx(10.0 * math.log10(300.0), abs=1e-9)


def test_the_fading_model_takes_the_reference_loss_it_is_given() -> None:
    free_space_at_one_m = log_distance_path_loss_db(1.0, FREQUENCY_HZ)
    referenced = residuals_of(
        fading_run(speed_mps=0.0, reference_loss_db=0.0, seed=1), speed_mps=0.0
    )
    default = residuals_of(fading_run(speed_mps=0.0, seed=1), speed_mps=0.0)

    assert default[0] - referenced[0] == pytest.approx(free_space_at_one_m, abs=1e-9)


def test_a_faded_packet_is_adjudicated_by_the_one_chain_or_not_at_all() -> None:
    from test_engine_and_golden_phy.support import PHY_FAILURES

    adapter = fading_run(speed_mps=300.0, k_factor_db=-30.0, duration_s=0.6)
    records = adapter.collect_results().packet_records

    assert len(records) > 250
    assert all(record.delivered_hop or record.failure_reason in PHY_FAILURES for record in records)
    # A deep fade is a PHY verdict on a packet that went out: its power is on record.
    lost = [record for record in records if not record.delivered_hop]
    assert lost and all(record.rx_power_dbm is not None for record in lost)


#: Modules whose clock or unseeded generator no engine code may touch, and the names on them.
_FORBIDDEN_ROOTS = {"time", "datetime", "random", "np", "numpy"}
_FORBIDDEN_NAMES = {
    "time",
    "monotonic",
    "perf_counter",
    "time_ns",
    "now",
    "utcnow",
    "random",
    "uniform",
    "randint",
    "choice",
    "seed",
    "gauss",
    "normal",
    "randn",
    "rand",
}


def _callee(node: ast.Call) -> str:
    """The dotted name a call is written as, ``module.attribute.name``."""
    parts: list[str] = []
    target = node.func
    while isinstance(target, ast.Attribute):
        parts.append(target.attr)
        target = target.value
    parts.append(target.id if isinstance(target, ast.Name) else "")
    return ".".join(reversed(parts))


def _reads_a_clock_or_an_unseeded_generator(node: ast.Call) -> bool:
    name = _callee(node)
    root, _, rest = name.partition(".")
    return root in _FORBIDDEN_ROOTS and rest.rpartition(".")[2] in _FORBIDDEN_NAMES


def test_the_engine_and_its_new_plugins_read_no_clock_and_no_unseeded_generator() -> None:
    # The detector itself is shown on calls it must catch, so that an empty result below is not
    # an idle one.
    for snippet in ("time.time()", "datetime.now()", "np.random.uniform(0, 1)", "random.seed(1)"):
        (call,) = [node for node in ast.walk(ast.parse(snippet)) if isinstance(node, ast.Call)]
        assert _reads_a_clock_or_an_unseeded_generator(call), snippet
    (harmless,) = [
        node
        for node in ast.walk(ast.parse("stream.uniform(0.0, 1.0)"))
        if isinstance(node, ast.Call)
    ]
    assert not _reads_a_clock_or_an_unseeded_generator(harmless)

    offenders = [
        f"{source.name}:{node.lineno} {_callee(node)}"
        for source in ENGINE_SOURCES
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and _reads_a_clock_or_an_unseeded_generator(node)
    ]

    assert offenders == []
    assert len(ENGINE_SOURCES) >= 17
