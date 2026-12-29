"""Jammers, spread spectrum, low-probability-of-intercept radio and a digital elevation model
(M4-T03).

Two pure modules of the reference engine are set against closed-form mathematics here,
:mod:`wsim.engine_ref.military_ew` and :mod:`wsim.engine_ref.terrain_dem`. Nothing in either reads
a clock, draws an unseeded number or keeps state between calls, so each figure follows from its
arguments alone and comes out the same in every process.

The terrain model is held to ITU-R P.526. The loss over a single knife-edge is ``J(v)`` for an
edge that stands ``v`` Fresnel units above the line of sight: about 6.03 dB where the edge just
touches the line and 13.93 dB where it stands ``sqrt(1/2)`` of a Fresnel radius above it. The
ground is lifted over the Earth's bulge, ``d1·d2 / (2·k·R)``, for an effective Earth ``k`` times
as tall as its radius.

``tests/test_m4`` is not a package, so this file imports nothing from another test directory.
"""

from __future__ import annotations

import inspect
import math
import os
import re
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np
import pytest

from wsim.engine_ref import military_ew, terrain_dem
from wsim.engine_ref.military_ew import (
    dsss_processing_gain_db,
    fhss_channel_hz,
    fhss_collision_probability,
    follower_jammer_band,
    lpi_detection_probability,
    reactive_jammer_active,
    sweep_jammer_band,
)
from wsim.engine_ref.terrain_dem import (
    DemGrid,
    TerrainLosResult,
    sample_elevation_m,
    terrain_los_loss,
)

SPEED_OF_LIGHT_MPS = 299_792_458.0
EARTH_RADIUS_M = 6_371_000.0
#: The band a sweep jammer of the tests is given, and how wide and how fast it sweeps.
BAND_LOW_HZ = 1.0e9
BAND_HIGH_HZ = 1.1e9
SWEEP_BANDWIDTH_HZ = 1.0e6
SWEEP_PERIOD_S = 1.0e-3
#: The 2.4 GHz band in 80 channels of 1 MHz, where a hopper of the tests calls.
HOP_BAND_LOW_HZ = 2.4e9
HOP_BAND_HIGH_HZ = 2.48e9
HOP_CHANNELS = 80
HOP_SEED = 42


def sweep(sim_time_s: float, **changes: Any) -> tuple[float, float]:
    """The band of the sweep jammer of the tests at ``sim_time_s``, with any setting changed."""
    settings: dict[str, Any] = {
        "band_low_hz": BAND_LOW_HZ,
        "band_high_hz": BAND_HIGH_HZ,
        "sweep_bandwidth_hz": SWEEP_BANDWIDTH_HZ,
        "sweep_period_s": SWEEP_PERIOD_S,
    }
    settings.update(changes)
    return sweep_jammer_band(sim_time_s, **settings)


def reactive(sim_time_s: float, **changes: Any) -> bool:
    """Whether a reactive jammer is on the air at ``sim_time_s``: it hears a signal at 10 s,
    takes half a second to react and then jams for two seconds, unless a setting is changed."""
    settings: dict[str, Any] = {
        "signal_detected_at_s": 10.0,
        "reaction_delay_s": 0.5,
        "dwell_s": 2.0,
    }
    settings.update(changes)
    return reactive_jammer_active(sim_time_s, **settings)


#: What a hopper of the tests is given: its seed and the band it hops in.
HOP_SETTINGS: dict[str, Any] = {
    "seed": HOP_SEED,
    "band_low_hz": HOP_BAND_LOW_HZ,
    "band_high_hz": HOP_BAND_HIGH_HZ,
    "num_channels": HOP_CHANNELS,
}


def hop(slot_index: int, **changes: Any) -> float:
    """Where a hopper of the tests calls in slot ``slot_index``, with any setting changed."""
    settings = {**HOP_SETTINGS, **changes}
    return fhss_channel_hz(slot_index, **settings)


# ---------------------------------------------------------------------------
# A sweep jammer
# ---------------------------------------------------------------------------

#: Other sweeps the swept window is followed in: ``(low, high, width, period)``.
OTHER_SWEEPS = (
    pytest.param(2.4e9, 2.4835e9, 20.0e6, 60.0e-6, id="an S band sweep"),
    pytest.param(0.0, 1.0e6, 999_999.0, 2.5, id="a window one hertz short of filling its band"),
    pytest.param(100.0, 100.0 + 1.0e-6, 1.0e-6 - 1.0e-9, 0.5, id="a narrow band"),
)


def test_the_swept_window_stays_strictly_inside_the_band_at_every_instant() -> None:
    instants = [step * SWEEP_PERIOD_S / 64 for step in range(64 * 3 + 1)]
    instants += [SWEEP_PERIOD_S, 5.0 * SWEEP_PERIOD_S, 1.0e6 * SWEEP_PERIOD_S, 12_345.6789]

    for sim_time_s in instants:
        low_hz, high_hz = sweep(sim_time_s)

        assert BAND_LOW_HZ < low_hz < high_hz < BAND_HIGH_HZ, sim_time_s
        assert high_hz - low_hz == pytest.approx(SWEEP_BANDWIDTH_HZ, rel=1e-9)


@pytest.mark.parametrize(
    ("band_low_hz", "band_high_hz", "sweep_bandwidth_hz", "sweep_period_s"), OTHER_SWEEPS
)
def test_whatever_the_band_the_swept_window_stays_strictly_inside_it(
    band_low_hz: float, band_high_hz: float, sweep_bandwidth_hz: float, sweep_period_s: float
) -> None:
    for step in range(65):
        low_hz, high_hz = sweep_jammer_band(
            step * sweep_period_s / 64,
            band_low_hz=band_low_hz,
            band_high_hz=band_high_hz,
            sweep_bandwidth_hz=sweep_bandwidth_hz,
            sweep_period_s=sweep_period_s,
        )

        assert band_low_hz < low_hz < high_hz < band_high_hz, step
        assert high_hz - low_hz == pytest.approx(sweep_bandwidth_hz, rel=1e-9)


def test_the_sweep_rises_across_the_band_and_returns_to_the_bottom_once_a_period() -> None:
    travel_hz = BAND_HIGH_HZ - BAND_LOW_HZ - SWEEP_BANDWIDTH_HZ

    def centre_hz(sim_time_s: float) -> float:
        low_hz, high_hz = sweep(sim_time_s)
        return (low_hz + high_hz) / 2.0

    start_hz = centre_hz(0.0)
    for fraction in (0.25, 0.5, 0.75):
        risen_hz = centre_hz(fraction * SWEEP_PERIOD_S) - start_hz

        assert risen_hz == pytest.approx(travel_hz * fraction, rel=1e-9)

    # A part in a million of the period before the fly-back the window is at the top of the band.
    low_hz, high_hz = sweep(SWEEP_PERIOD_S * (1.0 - 1.0e-6))

    assert low_hz == pytest.approx(BAND_HIGH_HZ - SWEEP_BANDWIDTH_HZ - 1.0e-6 * travel_hz, rel=1e-9)
    assert high_hz == pytest.approx(BAND_HIGH_HZ - 1.0e-6 * travel_hz, rel=1e-9)

    # At every whole number of periods it is back where it set out, whenever it is asked.
    for periods in (1, 2, 3, 64, 1000):
        assert sweep(periods * SWEEP_PERIOD_S) == sweep(0.0)
    # A period later it is where it was, to within the rounding of the two instants.
    assert sweep(12.345 + SWEEP_PERIOD_S) == pytest.approx(sweep(12.345), rel=1e-12)


def test_a_window_as_wide_as_the_band_stands_still_and_fills_it() -> None:
    for sim_time_s in (0.0, SWEEP_PERIOD_S / 2.0, SWEEP_PERIOD_S):
        window = sweep(sim_time_s, sweep_bandwidth_hz=BAND_HIGH_HZ - BAND_LOW_HZ)

        assert window == (BAND_LOW_HZ, BAND_HIGH_HZ)


@pytest.mark.parametrize(
    ("refused", "value", "complaint"),
    [
        pytest.param("sim_time_s", -1.0, "must not be negative", id="a negative instant"),
        pytest.param("sim_time_s", math.nan, "must be finite", id="an instant that is not one"),
        pytest.param("sim_time_s", True, "must be a number", id="a bool for an instant"),
        pytest.param("band_low_hz", -1.0, "must not be negative", id="a band below zero hertz"),
        pytest.param("band_high_hz", 1.0e9, "must be greater than band_low_hz", id="an empty band"),
        pytest.param(
            "band_high_hz", 0.9e9, "must be greater than band_low_hz", id="an inverted band"
        ),
        pytest.param("band_high_hz", math.inf, "must be finite", id="a band without a top"),
        pytest.param("band_low_hz", False, "must be a number", id="a bool for the band"),
        pytest.param("band_low_hz", "1e9", "must be a number", id="text for the band"),
        pytest.param("band_low_hz", None, "must be a number", id="nothing for the band"),
        pytest.param("sweep_bandwidth_hz", 0.0, "must be greater than zero", id="no bandwidth"),
        pytest.param(
            "sweep_bandwidth_hz", -1.0, "must be greater than zero", id="a negative width"
        ),
        pytest.param(
            "sweep_bandwidth_hz", 200.0e6, "must not exceed", id="a window wider than the band"
        ),
        pytest.param(
            "sweep_bandwidth_hz", math.nan, "must be finite", id="a width that is not one"
        ),
        pytest.param("sweep_period_s", 0.0, "must be greater than zero", id="no period"),
        pytest.param("sweep_period_s", -1.0, "must be greater than zero", id="a negative period"),
        pytest.param("sweep_period_s", True, "must be a number", id="a bool for the period"),
    ],
)
def test_a_sweep_with_an_invalid_argument_is_refused(
    refused: str, value: Any, complaint: str
) -> None:
    changes: dict[str, Any] = {}
    sim_time_s = 0.0
    if refused == "sim_time_s":
        sim_time_s = value
    else:
        changes[refused] = value

    with pytest.raises(ValueError, match=complaint):
        sweep(sim_time_s, **changes)


# ---------------------------------------------------------------------------
# A reactive jammer and a follower jammer
# ---------------------------------------------------------------------------


def test_a_reactive_jammer_jams_for_a_dwell_after_a_delay_from_the_signal() -> None:
    # Before anything is heard, and while it is still reacting, it stays off the air.
    for sim_time_s in (0.0, 9.999, 10.0, 10.499):
        assert not reactive(sim_time_s), sim_time_s

    # From the instant its reaction ends until the instant its dwell ends.
    for sim_time_s in (10.5, 10.75, 11.5, 12.25, 12.4999):
        assert reactive(sim_time_s), sim_time_s

    for sim_time_s in (12.5, 12.5001, 13.0, 1.0e6):
        assert not reactive(sim_time_s), sim_time_s


def test_a_reactive_jammer_that_reacts_at_once_is_on_the_air_from_the_instant_it_hears() -> None:
    on_the_air = {"signal_detected_at_s": 7.0, "reaction_delay_s": 0.0, "dwell_s": 1.0}

    assert reactive(7.0, **on_the_air)
    assert reactive(7.999, **on_the_air)
    assert not reactive(6.999, **on_the_air)
    assert not reactive(8.0, **on_the_air)


@pytest.mark.parametrize(
    ("refused", "value", "complaint"),
    [
        pytest.param("sim_time_s", -0.5, "must not be negative", id="a negative instant"),
        pytest.param(
            "signal_detected_at_s", -1.0, "must not be negative", id="heard before the run"
        ),
        pytest.param("reaction_delay_s", -0.1, "must not be negative", id="a negative delay"),
        pytest.param("dwell_s", 0.0, "must be greater than zero", id="no dwell"),
        pytest.param("dwell_s", -2.0, "must be greater than zero", id="a negative dwell"),
        pytest.param("dwell_s", math.inf, "must be finite", id="an endless dwell"),
        pytest.param(
            "signal_detected_at_s", math.nan, "must be finite", id="an instant that is not one"
        ),
        pytest.param("reaction_delay_s", False, "must be a number", id="a bool for a delay"),
        pytest.param("dwell_s", "2", "must be a number", id="text for a dwell"),
    ],
)
def test_a_reactive_jammer_with_an_invalid_argument_is_refused(
    refused: str, value: Any, complaint: str
) -> None:
    changes: dict[str, Any] = {}
    sim_time_s = 0.0
    if refused == "sim_time_s":
        sim_time_s = value
    else:
        changes[refused] = value

    with pytest.raises(ValueError, match=complaint):
        reactive(sim_time_s, **changes)


def test_a_follower_jams_a_band_as_wide_as_it_is_told_centred_on_the_signal_it_has_found() -> None:
    centre_hz = 2.441_75e9

    assert follower_jammer_band(centre_hz, jam_bandwidth_hz=20.0e6) == pytest.approx(
        (centre_hz - 10.0e6, centre_hz + 10.0e6)
    )
    assert follower_jammer_band(centre_hz, jam_bandwidth_hz=1.0e6) == pytest.approx(
        (centre_hz - 0.5e6, centre_hz + 0.5e6)
    )
    # Its tracking error is nothing unless one is given.
    assert follower_jammer_band(centre_hz, jam_bandwidth_hz=20.0e6, tracking_error_hz=0.0) == (
        follower_jammer_band(centre_hz, jam_bandwidth_hz=20.0e6)
    )


def test_a_follower_with_a_tracking_error_jams_where_it_believes_the_signal_to_be() -> None:
    centre_hz, bandwidth_hz, error_hz = 2.441_75e9, 20.0e6, -3.0e6

    for tracking_error_hz in (error_hz, -error_hz):
        believed_hz = centre_hz + tracking_error_hz

        assert follower_jammer_band(
            centre_hz, jam_bandwidth_hz=bandwidth_hz, tracking_error_hz=tracking_error_hz
        ) == pytest.approx((believed_hz - bandwidth_hz / 2.0, believed_hz + bandwidth_hz / 2.0))


def following(**changes: Any) -> tuple[float, float]:
    """The band of a follower jammer of the tests: 20 MHz wide about a signal found at 2.4 GHz,
    with any of its settings changed."""
    settings: dict[str, Any] = {"detected_center_hz": 2.4e9, "jam_bandwidth_hz": 20.0e6}
    settings.update(changes)
    return follower_jammer_band(**settings)


@pytest.mark.parametrize(
    ("refused", "value", "complaint"),
    [
        pytest.param("detected_center_hz", 0.0, "must be greater than zero", id="no signal"),
        pytest.param(
            "detected_center_hz", -2.4e9, "must be greater than zero", id="below zero hertz"
        ),
        pytest.param(
            "detected_center_hz", math.nan, "must be finite", id="a centre that is not one"
        ),
        pytest.param("detected_center_hz", True, "must be a number", id="a bool for a centre"),
        pytest.param("jam_bandwidth_hz", 0.0, "must be greater than zero", id="no bandwidth"),
        pytest.param(
            "jam_bandwidth_hz", -5.0e6, "must be greater than zero", id="a negative width"
        ),
        pytest.param("jam_bandwidth_hz", math.inf, "must be finite", id="an infinite width"),
        pytest.param("tracking_error_hz", math.inf, "must be finite", id="an infinite error"),
        pytest.param("tracking_error_hz", False, "must be a number", id="a bool for an error"),
    ],
)
def test_a_follower_with_an_invalid_argument_is_refused(
    refused: str, value: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        following(**{refused: value})


# ---------------------------------------------------------------------------
# Frequency-hopping spread spectrum
# ---------------------------------------------------------------------------


def test_every_hop_is_the_centre_of_a_channel_strictly_inside_the_band() -> None:
    channel_hz = (HOP_BAND_HIGH_HZ - HOP_BAND_LOW_HZ) / HOP_CHANNELS
    centres_hz = [HOP_BAND_LOW_HZ + (channel + 0.5) * channel_hz for channel in range(HOP_CHANNELS)]

    for slot_index in range(HOP_CHANNELS * 10):
        hop_hz = hop(slot_index)

        assert HOP_BAND_LOW_HZ < hop_hz < HOP_BAND_HIGH_HZ
        assert any(hop_hz == pytest.approx(centre_hz, rel=1e-12) for centre_hz in centres_hz)


def test_the_seed_and_the_slot_choose_the_channel_and_the_band_says_where_it_lies() -> None:
    # Over a band one hertz wide with four channels the centres are the odd eighths of a hertz.
    narrow = {"band_low_hz": 0.0, "band_high_hz": 1.0, "num_channels": 4}

    for slot_index in range(16):
        eighths = (0.125, 0.375, 0.625, 0.875)

        assert any(hop(slot_index, **narrow) == pytest.approx(eighth) for eighth in eighths)


def test_the_sequence_visits_every_channel_and_moves_on_from_each() -> None:
    channel_hz = (HOP_BAND_HIGH_HZ - HOP_BAND_LOW_HZ) / HOP_CHANNELS
    hops_hz = [hop(slot_index) for slot_index in range(HOP_CHANNELS * 40)]

    channels = [round((hop_hz - HOP_BAND_LOW_HZ) / channel_hz - 0.5) for hop_hz in hops_hz]

    assert set(channels) == set(range(HOP_CHANNELS))
    # It is a hopper and not a scanner: in three slots out of four it has changed channel.
    moved = [later != earlier for earlier, later in zip(channels, channels[1:], strict=False)]
    assert sum(moved) > 0.75 * len(moved)


def test_a_hop_follows_from_its_slot_and_its_seed_and_from_nothing_else() -> None:
    first = [hop(slot_index) for slot_index in range(HOP_CHANNELS)]
    for slot_index in range(HOP_CHANNELS):
        hop(slot_index, seed=7)
        sweep(slot_index * SWEEP_PERIOD_S)

    again = [hop(slot_index) for slot_index in range(HOP_CHANNELS - 1, -1, -1)]

    assert again == list(reversed(first))


def test_two_radios_with_different_seeds_hop_differently() -> None:
    for other_seed in (0, 43, -7, 2**70):
        assert [hop(slot_index, seed=other_seed) for slot_index in range(32)] != [
            hop(slot_index) for slot_index in range(32)
        ]


_PROCESS_PROBE = """
import numpy as np

from wsim.engine_ref.military_ew import fhss_channel_hz
from wsim.engine_ref.terrain_dem import DemGrid

hops = [
    fhss_channel_hz(slot, seed=42, band_low_hz=2.4e9, band_high_hz=2.48e9, num_channels=80)
    for slot in range(16)
]
print(" ".join(repr(hop) for hop in hops))
print(hash(DemGrid(np.zeros((2, 3)), (0.0, 0.0), 10.0)))
"""


@pytest.mark.parametrize("hash_seed", ["0", "987654321"])
def test_hops_and_a_grids_hash_are_the_same_in_another_process_whatever_its_hash_seed(
    hash_seed: str,
) -> None:
    # Python salts its hash of a text from one process to the next: a sequence that leaned on it
    # would be different in every run, and the same within one interpreter. The hash of a grid is
    # read here as well, since a grid holds bytes.
    repo_root = Path(__file__).resolve().parents[2]

    completed = subprocess.run(
        [sys.executable, "-c", _PROCESS_PROBE],
        capture_output=True,
        text=True,
        check=True,
        cwd=repo_root,
        env={**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": str(repo_root)},
    )

    hops_line, grid_hash = completed.stdout.splitlines()

    assert [float(word) for word in hops_line.split()] == [hop(slot) for slot in range(16)]
    assert int(grid_hash) == hash(land((2, 3)))


@pytest.mark.parametrize(
    ("refused", "value", "complaint"),
    [
        pytest.param("num_channels", 0, "must be at least 1", id="no channel"),
        pytest.param("num_channels", -3, "must be at least 1", id="a negative channel count"),
        pytest.param(
            "num_channels", 2.5, "must be a whole number", id="a fractional channel count"
        ),
        pytest.param("num_channels", 80.0, "must be a whole number", id="a float for a count"),
        pytest.param("num_channels", True, "must be a whole number", id="a bool for a count"),
        pytest.param("band_high_hz", 2.4e9, "must be greater than band_low_hz", id="an empty band"),
        pytest.param(
            "band_high_hz", 2.0e9, "must be greater than band_low_hz", id="an inverted band"
        ),
        pytest.param("band_low_hz", -1.0, "must not be negative", id="a band below zero hertz"),
        pytest.param("band_low_hz", math.nan, "must be finite", id="a band that is not one"),
    ],
)
def test_a_hop_with_an_invalid_band_or_channel_count_is_refused(
    refused: str, value: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        hop(0, **{refused: value})


@pytest.mark.parametrize(
    ("refused", "value", "complaint"),
    [
        pytest.param("slot_index", -1, "must not be negative", id="a slot before the run"),
        pytest.param("slot_index", 1.0, "must be a whole number", id="a float for a slot"),
        pytest.param("slot_index", True, "must be a whole number", id="a bool for a slot"),
        pytest.param("slot_index", "0", "must be a whole number", id="text for a slot"),
        pytest.param("seed", 1.5, "must be a whole number", id="a fractional seed"),
        pytest.param("seed", False, "must be a whole number", id="a bool for a seed"),
        pytest.param("seed", None, "must be a whole number", id="nothing for a seed"),
    ],
)
def test_a_hop_asked_for_by_an_invalid_slot_or_seed_is_refused(
    refused: str, value: Any, complaint: str
) -> None:
    settings = {**HOP_SETTINGS, refused: value}

    with pytest.raises(ValueError, match=complaint):
        fhss_channel_hz(**{"slot_index": 0, **settings})


def test_the_share_of_the_channels_a_hopper_can_land_on_that_are_jammed() -> None:
    assert fhss_collision_probability(80, 20) == 0.25
    assert fhss_collision_probability(80, 1) == pytest.approx(0.0125)
    assert fhss_collision_probability(80, 0) == 0.0
    assert fhss_collision_probability(80, 80) == 1.0
    assert fhss_collision_probability(1, 1) == 1.0


def test_a_count_of_jammed_channels_beyond_the_channels_is_held_to_what_it_can_mean() -> None:
    assert fhss_collision_probability(80, 200) == 1.0
    assert fhss_collision_probability(80, -5) == 0.0


@pytest.mark.parametrize(
    ("num_channels", "jammed_channels", "complaint"),
    [
        pytest.param(0, 0, "num_channels must be at least 1", id="no channel"),
        pytest.param(-1, 0, "num_channels must be at least 1", id="a negative channel count"),
        pytest.param(80.0, 1, "must be a whole number", id="a float for a channel count"),
        pytest.param(True, 1, "must be a whole number", id="a bool for a channel count"),
        pytest.param(80, 0.5, "must be a whole number", id="a fractional jammed count"),
        pytest.param(80, math.nan, "must be a whole number", id="a count that is not one"),
        pytest.param(80, True, "must be a whole number", id="a bool for a jammed count"),
    ],
)
def test_a_collision_probability_asked_for_by_an_invalid_count_is_refused(
    num_channels: Any, jammed_channels: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        fhss_collision_probability(num_channels, jammed_channels)


# ---------------------------------------------------------------------------
# Direct-sequence spread spectrum
# ---------------------------------------------------------------------------


def test_the_processing_gain_is_the_ratio_of_the_chip_rate_to_the_symbol_rate_in_decibels() -> None:
    assert dsss_processing_gain_db(11.0e6, 1.0e6) == pytest.approx(10.41392685, abs=1e-8)
    assert dsss_processing_gain_db(1023.0e3, 1.0e3) == pytest.approx(30.0987563, abs=1e-7)
    # Chips at the symbol rate spread nothing.
    assert dsss_processing_gain_db(1.0e6, 1.0e6) == 0.0
    assert dsss_processing_gain_db(1_000_000, 1_000_000) == 0.0
    # Ten times as many chips per symbol is ten decibels.
    assert dsss_processing_gain_db(10.0e6, 1.0e6) == pytest.approx(10.0)


def test_the_processing_gain_is_never_a_loss() -> None:
    for symbol_rate_hz in (1.0e3, 1.0e6, 12.5e6):
        gains_db = [
            dsss_processing_gain_db(symbol_rate_hz * chips, symbol_rate_hz)
            for chips in (1.0, 1.5, 2.0, 8.0, 63.0, 1024.0)
        ]

        assert min(gains_db) >= 0.0
        assert gains_db == sorted(gains_db)


def test_a_chip_rate_below_the_symbol_rate_is_refused() -> None:
    with pytest.raises(
        ValueError, match="chip_rate_hz must be greater than or equal to symbol_rate_hz"
    ):
        dsss_processing_gain_db(1_000_000.0, 2_000_000.0)


@pytest.mark.parametrize(
    ("chip_rate_hz", "symbol_rate_hz", "complaint"),
    [
        pytest.param(1.0e6, 4.0e6, "chip_rate_hz must be greater than or equal", id="fewer chips"),
        pytest.param(0.0, 1.0e6, "chip_rate_hz must be greater than zero", id="no chips"),
        pytest.param(-1.0e6, 1.0e6, "chip_rate_hz must be greater than zero", id="negative chips"),
        pytest.param(math.nan, 1.0e6, "chip_rate_hz must be finite", id="a chip rate not one"),
        pytest.param(math.inf, 1.0e6, "chip_rate_hz must be finite", id="an endless chip rate"),
        pytest.param(True, 1.0e6, "chip_rate_hz must be a number", id="a bool for a chip rate"),
        pytest.param(1.0e6, 0.0, "symbol_rate_hz must be greater than zero", id="no symbols"),
        pytest.param(
            1.0e6, -1.0e3, "symbol_rate_hz must be greater than zero", id="negative symbols"
        ),
        pytest.param(1.0e6, math.inf, "symbol_rate_hz must be finite", id="an endless symbol rate"),
        pytest.param(1.0e6, "1e6", "symbol_rate_hz must be a number", id="text for a symbol rate"),
    ],
)
def test_a_processing_gain_asked_for_by_an_invalid_rate_is_refused(
    chip_rate_hz: Any, symbol_rate_hz: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        dsss_processing_gain_db(chip_rate_hz, symbol_rate_hz)


# ---------------------------------------------------------------------------
# Low probability of intercept: a radiometer's chance of finding a signal
# ---------------------------------------------------------------------------


def radiometer(rx_snr_db: float, **changes: Any) -> float:
    """What a radiometer of the tests reports of a signal ``rx_snr_db`` decibels from the noise
    floor: it integrates for 1 ms over 1 MHz and accepts one false alarm in a million."""
    settings: dict[str, Any] = {"integration_time_s": 1.0e-3, "bandwidth_hz": 1.0e6}
    settings.update(changes)
    return lpi_detection_probability(rx_snr_db, **settings)


def test_with_no_signal_to_find_a_radiometer_reports_its_false_alarm_rate() -> None:
    # −10,000 dB is a ratio of one in 10^1000: as a floating-point number it is zero.
    assert radiometer(-10_000.0) == 1.0e-6
    assert radiometer(-10_000.0, false_alarm_rate=0.01) == 0.01
    # A signal 200 dB below the noise leaves the rate as it was, to twelve digits.
    assert radiometer(-200.0) == pytest.approx(1.0e-6, rel=1e-12)


def test_a_radiometer_detects_a_signal_as_the_normal_tail_beyond_its_threshold() -> None:
    """``P_d = Q(Q^-1(P_fa) − sqrt(T·B)·SNR)``: the tail of the normal distribution beyond the
    threshold set for its false alarm rate, moved down by the signal once it has been integrated
    over ``T·B``. The threshold for one false alarm in a million stands 4.7534 standard deviations
    out; the tail is read here through the standard normal's own distribution function, a second
    route to the same tail."""
    threshold = -NormalDist().inv_cdf(1.0e-6)

    assert threshold == pytest.approx(4.7534243, abs=1.0e-7)

    for rx_snr_db in (-30.0, -20.0, -15.0, -10.0, -5.0):
        integrated_snr = math.sqrt(1.0e-3 * 1.0e6) * 10.0 ** (rx_snr_db / 10.0)

        assert radiometer(rx_snr_db) == pytest.approx(
            1.0 - NormalDist().cdf(threshold - integrated_snr), rel=1e-9
        )


@pytest.mark.parametrize(
    ("rx_snr_db", "expected"),
    [
        pytest.param(-20.0, 4.556_903_6e-6, id="20 dB below the noise"),
        pytest.param(-15.0, 8.721_761e-5, id="15 dB below the noise"),
        pytest.param(-10.0, 0.055_788_288_16, id="10 dB below the noise"),
        pytest.param(0.0, 1.0, id="level with the noise"),
    ],
)
def test_the_detection_probability_at_four_signal_levels(rx_snr_db: float, expected: float) -> None:
    assert radiometer(rx_snr_db) == pytest.approx(expected, rel=1e-8)


def test_a_stronger_signal_a_longer_integration_or_a_wider_band_makes_a_find_more_likely() -> None:
    signal_levels_db = [-40.0 + 0.5 * step for step in range(61)]
    detections = [radiometer(rx_snr_db) for rx_snr_db in signal_levels_db]

    assert detections == sorted(detections)
    assert all(later > earlier for earlier, later in zip(detections, detections[1:], strict=False))

    at_ten_db_down = radiometer(-10.0)
    for wider_by in (2.0, 10.0, 100.0):
        assert radiometer(-10.0, integration_time_s=1.0e-3 * wider_by) > at_ten_db_down
        assert radiometer(-10.0, bandwidth_hz=1.0e6 * wider_by) > at_ten_db_down


def test_a_radiometer_that_accepts_more_false_alarms_finds_more_signals() -> None:
    rates = (1.0e-9, 1.0e-6, 1.0e-3, 0.1, 0.5, 0.9)
    detections = [radiometer(-12.0, false_alarm_rate=rate) for rate in rates]

    assert detections == sorted(detections)
    assert all(later > earlier for earlier, later in zip(detections, detections[1:], strict=False))


def test_the_detection_probability_stays_between_zero_and_one_for_extreme_arguments() -> None:
    # A signal no floating-point ratio can hold is found for certain, and one no ratio can hold
    # is not found at all.
    assert radiometer(1.0e9) == 1.0
    assert radiometer(1.0e300) == 1.0
    assert radiometer(-1.0e9) == 1.0e-6

    # A time-bandwidth product too large or too small for a float is integrated all the same:
    # 2000 dB over 10^-400 is 10^-200·10^200, a ratio of one.
    assert radiometer(-10.0, integration_time_s=1.0e200, bandwidth_hz=1.0e200) == 1.0
    assert radiometer(2000.0, integration_time_s=1.0e-200, bandwidth_hz=1.0e-200) == (
        pytest.approx(8.721_761e-5, rel=1e-8)
    )


@pytest.mark.parametrize(
    ("refused", "value", "complaint"),
    [
        pytest.param("rx_snr_db", math.nan, "rx_snr_db must be finite", id="an SNR not one"),
        pytest.param("rx_snr_db", math.inf, "rx_snr_db must be finite", id="an infinite SNR"),
        pytest.param("rx_snr_db", True, "rx_snr_db must be a number", id="a bool for an SNR"),
        pytest.param("rx_snr_db", "0", "rx_snr_db must be a number", id="text for an SNR"),
        pytest.param(
            "integration_time_s", 0.0, "integration_time_s must be greater than zero", id="no time"
        ),
        pytest.param(
            "integration_time_s",
            -1.0e-3,
            "integration_time_s must be greater than zero",
            id="negative time",
        ),
        pytest.param(
            "bandwidth_hz", 0.0, "bandwidth_hz must be greater than zero", id="no bandwidth"
        ),
        pytest.param(
            "bandwidth_hz", math.inf, "bandwidth_hz must be finite", id="an infinite band"
        ),
        pytest.param(
            "false_alarm_rate",
            0.0,
            "false_alarm_rate must lie strictly between 0 and 1",
            id="never",
        ),
        pytest.param(
            "false_alarm_rate",
            1.0,
            "false_alarm_rate must lie strictly between 0 and 1",
            id="always",
        ),
        pytest.param(
            "false_alarm_rate",
            -0.1,
            "false_alarm_rate must lie strictly between 0 and 1",
            id="below zero",
        ),
        pytest.param(
            "false_alarm_rate",
            1.5,
            "false_alarm_rate must lie strictly between 0 and 1",
            id="above one",
        ),
        pytest.param(
            "false_alarm_rate", math.nan, "false_alarm_rate must be finite", id="a rate not one"
        ),
        pytest.param(
            "false_alarm_rate", True, "false_alarm_rate must be a number", id="a bool for a rate"
        ),
    ],
)
def test_a_radiometer_with_an_invalid_argument_is_refused(
    refused: str, value: Any, complaint: str
) -> None:
    changes: dict[str, Any] = {}
    rx_snr_db = 0.0
    if refused == "rx_snr_db":
        rx_snr_db = value
    else:
        changes[refused] = value

    with pytest.raises(ValueError, match=complaint):
        radiometer(rx_snr_db, **changes)


# ---------------------------------------------------------------------------
# A digital elevation model
# ---------------------------------------------------------------------------

#: The path of the scenes: 1 km between two masts 25 m high, at 2 GHz.
TRANSMITTER_M = (0.0, 10.0, 25.0)
RECEIVER_M = (1000.0, 10.0, 25.0)
PATH_LENGTH_M = 1000.0
MAST_M = 25.0
S_BAND_HZ = 2.0e9
WAVELENGTH_M = SPEED_OF_LIGHT_MPS / S_BAND_HZ
#: How high the Earth's bulge lifts the ground above the line between two points 500 m from
#: either end of the path, for an effective Earth ``4/3`` of its radius: ``d1·d2 / (2·k·R)``.
BULGE_M = (PATH_LENGTH_M / 2.0) ** 2 / (2.0 * (4.0 / 3.0) * EARTH_RADIUS_M)


def land(shape: tuple[int, int] = (3, 101), *, step_m: float = 10.0) -> DemGrid:
    """A level plain at sea level: ``shape[1]`` samples along ``x`` and ``shape[0]`` along ``y``
    from the origin, ``step_m`` apart."""
    return DemGrid(np.zeros(shape), (0.0, 0.0), step_m)


def ridge(height_m: float) -> DemGrid:
    """The plain with one sample of each row raised to ``height_m``: a wall one sample wide
    across the middle of the path."""
    elevations_m = np.zeros((3, 101))
    elevations_m[:, 50] = height_m
    return DemGrid(elevations_m, (0.0, 0.0), 10.0)


def profile(grid: DemGrid, **settings: Any) -> TerrainLosResult:
    """The path of the scenes over ``grid``, with any of its settings changed."""
    options: dict[str, Any] = {
        "tx_pos_m": TRANSMITTER_M,
        "rx_pos_m": RECEIVER_M,
        "freq_hz": S_BAND_HZ,
    }
    options.update(settings)
    return terrain_los_loss(grid, **options)


def fresnel_radius_m(distance_from_tx_m: float, path_length_m: float = PATH_LENGTH_M) -> float:
    """The radius of the first Fresnel zone where a path stands ``distance_from_tx_m`` from its
    transmitter: ``sqrt(λ·d1·d2 / d)``, for the scenes' 2 GHz."""
    distance_to_rx_m = path_length_m - distance_from_tx_m
    return math.sqrt(WAVELENGTH_M * distance_from_tx_m * distance_to_rx_m / path_length_m)


def knife_edge_loss_db(obstruction_m: float, path_length_m: float = PATH_LENGTH_M) -> float:
    """The loss over a single knife-edge at the middle of a path of ``path_length_m`` whose top
    stands ``obstruction_m`` above the line of sight: ITU-R P.526 gives ``v`` in Fresnel units
    and ``J(v)`` in decibels."""
    v = obstruction_m * math.sqrt(2.0) / fresnel_radius_m(path_length_m / 2.0, path_length_m)
    if v <= -0.78:
        return 0.0
    return 6.9 + 20.0 * math.log10(math.sqrt((v - 0.1) ** 2 + 1.0) + v - 0.1)


def test_a_level_plain_is_seen_over_with_nothing_lost() -> None:
    result = profile(land())

    assert result.is_los is True
    assert result.diffraction_loss_db == 0.0
    # The closest the ground comes to the line of sight is a mast's height below it, less the
    # bulge of the Earth at the middle of the path.
    assert result.max_obstruction_m == pytest.approx(-MAST_M + BULGE_M, rel=1e-9)


def test_a_ridge_narrower_than_the_space_between_two_samples_is_still_found() -> None:
    """The ridge is one sample wide and stands at the middle of the path. The evenly spaced
    samples fall at 1/65, 2/65, ... of the way when there are 64 of them, at 1/3 and 2/3 when
    there are two, and at 1/101, 2/101, ... when there are 100: never where the ridge stands.
    Between two samples the ground rises to its top and falls again, so the top is read where the
    path crosses it."""
    obstruction_m = 40.0 + BULGE_M - MAST_M

    for num_samples in (2, 64, 100):
        result = profile(ridge(40.0), num_samples=num_samples)

        assert result.is_los is False, num_samples
        assert result.max_obstruction_m == pytest.approx(obstruction_m), num_samples
        assert result.diffraction_loss_db == pytest.approx(
            knife_edge_loss_db(obstruction_m), rel=1e-9
        ), num_samples


@pytest.mark.parametrize(
    ("v", "loss_db"),
    [
        pytest.param(-0.78, 0.0, id="clearing 0.55 of the Fresnel zone"),
        pytest.param(-0.5, 1.959_249_7, id="clearing 0.35 of the Fresnel zone"),
        pytest.param(0.0, 6.032_852_2, id="just touching the line"),
        pytest.param(1.0, 13.925_728_9, id="0.707 of a radius above the line"),
        pytest.param(2.0, 19.042_859_5, id="1.414 of a radius above the line"),
    ],
)
def test_the_loss_over_a_knife_edge_is_what_itu_r_p_526_gives(v: float, loss_db: float) -> None:
    """A ridge one sample wide at the middle of the path, its top set ``v`` Fresnel units from the
    line of sight. Where the edge clears 0.55 of the first Fresnel zone the loss is nothing; where
    it just touches the line half the field is lost, 6.03 dB; from there the loss grows by 20 dB
    for every ten times the edge stands higher above the line."""
    obstruction_m = v * fresnel_radius_m(PATH_LENGTH_M / 2.0) / math.sqrt(2.0)

    result = profile(ridge(MAST_M - BULGE_M + obstruction_m))

    assert result.diffraction_loss_db == pytest.approx(loss_db, abs=1.0e-6)
    assert result.max_obstruction_m == pytest.approx(obstruction_m, abs=1.0e-9)
    if v > 0.0:
        assert result.is_los is False
    else:
        assert result.is_los is True


def test_the_loss_grows_with_the_height_of_the_ridge_above_the_line() -> None:
    losses_db = [
        profile(ridge(height_m)).diffraction_loss_db for height_m in (25.0, 30.0, 40.0, 80.0)
    ]

    assert losses_db == sorted(losses_db)
    assert losses_db[0] < losses_db[-1]
    assert all(math.isfinite(loss_db) for loss_db in losses_db)


def test_raising_the_masts_clears_a_ridge() -> None:
    low = profile(ridge(40.0))
    high = terrain_los_loss(ridge(40.0), (0.0, 10.0, 60.0), (1000.0, 10.0, 60.0), S_BAND_HZ)

    assert low.is_los is False
    assert high.is_los is True
    assert high.diffraction_loss_db == 0.0
    assert high.max_obstruction_m == pytest.approx(-20.0 + BULGE_M, rel=1e-9)


def test_the_bulge_of_the_effective_earth_decides_what_two_masts_see_of_each_other() -> None:
    plain = land((3, 201), step_m=100.0)
    masts = ((0.0, 100.0, 30.0), (20_000.0, 100.0, 30.0))

    def seen(k_factor: float) -> TerrainLosResult:
        return terrain_los_loss(plain, masts[0], masts[1], S_BAND_HZ, k_factor=k_factor)

    for k_factor in (4.0 / 3.0, 1.0, 0.7):
        result = seen(k_factor)
        bulge_m = 20_000.0**2 / (8.0 * k_factor * EARTH_RADIUS_M)

        assert result.is_los is True, k_factor
        assert result.diffraction_loss_db == 0.0, k_factor
        assert result.max_obstruction_m == pytest.approx(-30.0 + bulge_m, rel=1e-9), k_factor

    # With an Earth half as effective the line of sight is clear, but the ground has come into
    # the first Fresnel zone and costs a fraction of a decibel; with one a third as effective it
    # costs four; with one a fifth as effective the ground stands above the line.
    assert seen(0.5).is_los is True
    assert seen(0.5).diffraction_loss_db == pytest.approx(0.274_748, abs=1.0e-6)
    assert seen(0.3).is_los is True
    assert seen(0.3).diffraction_loss_db == pytest.approx(4.345_507, abs=1.0e-6)
    assert seen(0.2).is_los is False
    assert seen(0.2).diffraction_loss_db == pytest.approx(10.104_293, abs=1.0e-6)


def test_two_antennas_on_the_ground_are_hidden_from_each_other_by_the_earth_itself() -> None:
    plain = land((3, 201), step_m=100.0)
    path_length_m = 20_000.0
    bulge_m = path_length_m**2 / (8.0 * (4.0 / 3.0) * EARTH_RADIUS_M)

    result = terrain_los_loss(plain, (0.0, 100.0, 0.0), (20_000.0, 100.0, 0.0), S_BAND_HZ)

    assert result.is_los is False
    assert result.max_obstruction_m == pytest.approx(bulge_m, rel=1e-9)
    assert result.diffraction_loss_db == pytest.approx(
        knife_edge_loss_db(bulge_m, path_length_m), rel=1e-9
    )


def test_an_antenna_standing_on_the_ground_is_not_its_own_obstacle() -> None:
    """The transmitter stands on a plain and the receiver hangs 100 m above it 1 km away, so the
    ground leaves the line of sight at once. Only the interior of the path is read: at the
    transmitter the ground and the line of sight are the same point."""
    result = terrain_los_loss(land(), (0.0, 10.0, 0.0), (1000.0, 10.0, 100.0), S_BAND_HZ)

    assert result.is_los is True
    assert result.max_obstruction_m < 0.0
    assert result.diffraction_loss_db == 0.0


def test_ground_beside_the_path_does_not_obstruct_it() -> None:
    elevations_m = np.zeros((3, 101))
    elevations_m[0, :] = 500.0

    result = profile(DemGrid(elevations_m, (0.0, 0.0), 10.0))

    assert result.is_los is True
    assert result.diffraction_loss_db == 0.0
    assert result.max_obstruction_m == pytest.approx(-MAST_M + BULGE_M, rel=1e-9)


def test_a_path_that_runs_diagonally_is_read_where_it_crosses_the_ground() -> None:
    elevations_m = np.zeros((3, 101))
    elevations_m[1, :] = 40.0
    wall = DemGrid(elevations_m, (0.0, 0.0), 10.0)

    across = terrain_los_loss(wall, (0.0, 0.0, 25.0), (1000.0, 20.0, 25.0), S_BAND_HZ)
    beside = terrain_los_loss(wall, (0.0, 0.0, 25.0), (1000.0, 0.0, 25.0), S_BAND_HZ)
    # The path is 1,000.2 m long, and the Earth's bulge follows its length.
    bulge_m = (math.hypot(1000.0, 20.0) / 2.0) ** 2 / (2.0 * (4.0 / 3.0) * EARTH_RADIUS_M)

    assert across.is_los is False
    assert across.max_obstruction_m == pytest.approx(40.0 + bulge_m - MAST_M)
    assert beside.is_los is True
    assert beside.diffraction_loss_db == 0.0


def test_the_same_path_over_the_same_ground_reads_the_same_every_time() -> None:
    first = profile(ridge(40.0))
    profile(land())
    profile(ridge(90.0), k_factor=0.5)
    sample_elevation_m(land(), 500.0, 10.0)

    assert profile(ridge(40.0)) == first
    assert isinstance(first, TerrainLosResult)
    with pytest.raises(FrozenInstanceError):
        first.is_los = True  # type: ignore[misc]


# ---------------------------------------------------------------------------
# The height of the ground between samples, and the edge of the grid
# ---------------------------------------------------------------------------


def test_the_ground_is_read_at_a_sample_and_between_four_of_them() -> None:
    grid = DemGrid(np.array([[0.0, 4.0], [8.0, 0.0]]), (100.0, 200.0), 10.0)

    # x runs along the columns and y along the rows: one sample over is 4 m and one down 8 m.
    assert sample_elevation_m(grid, 100.0, 200.0) == 0.0
    assert sample_elevation_m(grid, 110.0, 200.0) == 4.0
    assert sample_elevation_m(grid, 100.0, 210.0) == 8.0
    assert sample_elevation_m(grid, 110.0, 210.0) == 0.0

    # A quarter of the way across the cell and half way down: the mean of the two it stands
    # between, and at the centre the mean of all four.
    assert sample_elevation_m(grid, 102.5, 205.0) == pytest.approx(3.5)
    assert sample_elevation_m(grid, 105.0, 205.0) == pytest.approx(3.0)
    assert sample_elevation_m(grid, 107.5, 202.5) == pytest.approx(2.75)


def test_a_table_of_heights_given_as_lists_is_kept_as_float64() -> None:
    grid = DemGrid([[0.0, 1.5], [3.0, 4.5]], (0.0, 0.0), 1.0)  # type: ignore[arg-type]

    assert grid.elevations_m.dtype == np.float64
    assert grid.elevations_m.shape == (2, 2)
    assert sample_elevation_m(grid, 1.0, 1.0) == 4.5


def test_the_edge_of_the_grid_is_the_edge_of_the_ground() -> None:
    grid = land()

    for x_m, y_m in ((0.0, 0.0), (1000.0, 0.0), (0.0, 20.0), (1000.0, 20.0), (500.0, 10.0)):
        assert sample_elevation_m(grid, x_m, y_m) == 0.0

    for x_m, y_m in ((-0.001, 10.0), (1000.001, 10.0), (500.0, -0.001), (500.0, 20.001)):
        with pytest.raises(ValueError, match="outside"):
            sample_elevation_m(grid, x_m, y_m)
    with pytest.raises(ValueError, match="outside"):
        sample_elevation_m(grid, 500.0, 1.0e9)
    with pytest.raises(ValueError, match="outside"):
        sample_elevation_m(grid, -50.0, 10.0)


def one_row_and_one_column(
    heights_m: tuple[float, ...] = (0.0, 10.0, 20.0, 30.0, 40.0),
) -> tuple[DemGrid, DemGrid]:
    """Two grids that hold the same five heights 10 m apart from the origin: one as its only row
    along ``x``, and one as its only column along ``y``."""
    line = np.array(heights_m)

    return DemGrid(line.reshape(1, 5), (0.0, 0.0), 10.0), DemGrid(
        line.reshape(5, 1), (0.0, 0.0), 10.0
    )


def test_a_grid_with_one_row_is_read_along_its_samples_and_nowhere_beside_them() -> None:
    row, _column = one_row_and_one_column()

    for index, height_m in enumerate((0.0, 10.0, 20.0, 30.0, 40.0)):
        assert sample_elevation_m(row, index * 10.0, 0.0) == height_m

    assert sample_elevation_m(row, 25.0, 0.0) == pytest.approx(25.0)
    assert sample_elevation_m(row, 5.0, 0.0) == pytest.approx(5.0)

    # Off the row there is no ground to read: the grid is not widened by a guess.
    for x_m, y_m in ((20.0, 0.1), (20.0, -0.1), (50.0, 0.0), (-10.0, 0.0)):
        with pytest.raises(ValueError, match="outside"):
            sample_elevation_m(row, x_m, y_m)


def test_a_grid_with_one_column_is_read_along_its_samples_and_nowhere_beside_them() -> None:
    _row, column = one_row_and_one_column()

    for index, height_m in enumerate((0.0, 10.0, 20.0, 30.0, 40.0)):
        assert sample_elevation_m(column, 0.0, index * 10.0) == height_m

    assert sample_elevation_m(column, 0.0, 25.0) == pytest.approx(25.0)

    for x_m, y_m in ((0.1, 20.0), (-0.1, 20.0), (0.0, 50.0), (0.0, -10.0)):
        with pytest.raises(ValueError, match="outside"):
            sample_elevation_m(column, x_m, y_m)


def test_a_grid_with_one_sample_holds_that_height_and_nothing_beside_it() -> None:
    single = DemGrid(np.array([[7.5]]), (5.0, 5.0), 10.0)

    assert sample_elevation_m(single, 5.0, 5.0) == 7.5

    for x_m, y_m in ((5.1, 5.0), (5.0, 4.9), (15.0, 5.0), (0.0, 0.0)):
        with pytest.raises(ValueError, match="outside"):
            sample_elevation_m(single, x_m, y_m)


@pytest.mark.parametrize(
    ("shape", "transmitter", "receiver"),
    [
        pytest.param((1, 5), (0.0, 0.0, 25.0), (40.0, 0.0, 25.0), id="along a single row"),
        pytest.param((5, 1), (0.0, 0.0, 25.0), (0.0, 40.0, 25.0), id="along a single column"),
    ],
)
def test_a_path_along_a_grid_with_one_row_or_one_column_is_read_like_any_other(
    shape: tuple[int, int],
    transmitter: tuple[float, float, float],
    receiver: tuple[float, float, float],
) -> None:
    level = DemGrid(np.zeros(5).reshape(shape), (0.0, 0.0), 10.0)
    # The same path over ground that rises to one sample in its middle, 40 m high.
    ridged = DemGrid(np.array([0.0, 0.0, 40.0, 0.0, 0.0]).reshape(shape), (0.0, 0.0), 10.0)
    path_length_m = 40.0
    bulge_m = (path_length_m / 2.0) ** 2 / (2.0 * (4.0 / 3.0) * EARTH_RADIUS_M)

    over_level = terrain_los_loss(level, transmitter, receiver, S_BAND_HZ)
    over_ridge = terrain_los_loss(ridged, transmitter, receiver, S_BAND_HZ)

    assert over_level.is_los is True
    assert over_level.diffraction_loss_db == 0.0
    assert over_level.max_obstruction_m == pytest.approx(-25.0 + bulge_m, rel=1e-9)
    assert over_ridge.is_los is False
    assert over_ridge.max_obstruction_m == pytest.approx(15.0 + bulge_m)
    assert over_ridge.diffraction_loss_db == pytest.approx(
        knife_edge_loss_db(15.0 + bulge_m, path_length_m), rel=1e-9
    )


def test_a_path_over_a_grid_with_one_sample_is_refused_for_having_nowhere_to_go() -> None:
    single = DemGrid(np.array([[7.5]]), (5.0, 5.0), 10.0)

    with pytest.raises(ValueError, match="must not stand at the same place"):
        terrain_los_loss(single, (5.0, 5.0, 25.0), (5.0, 5.0, 30.0), S_BAND_HZ)
    with pytest.raises(ValueError, match="outside"):
        terrain_los_loss(single, (5.0, 5.0, 25.0), (15.0, 5.0, 30.0), S_BAND_HZ)


@pytest.mark.parametrize(
    ("x_m", "y_m"), [(math.nan, 10.0), (500.0, math.inf), (True, 10.0), ("500", 10.0), (None, 10.0)]
)
def test_a_place_that_is_not_a_pair_of_finite_numbers_is_refused(x_m: Any, y_m: Any) -> None:
    with pytest.raises(ValueError, match="must be"):
        sample_elevation_m(land(), x_m, y_m)


def test_a_grid_must_be_given_where_a_place_is_asked_for() -> None:
    with pytest.raises(ValueError, match="DemGrid"):
        sample_elevation_m(np.zeros((3, 3)), 0.0, 0.0)  # type: ignore[arg-type]


def test_a_sample_marked_as_missing_is_not_read_as_ground() -> None:
    elevations_m = np.zeros((3, 3))
    elevations_m[1, 1] = -9999.0
    missing = DemGrid(elevations_m, (0.0, 0.0), 10.0, nodata=-9999.0)

    with pytest.raises(ValueError, match="no elevation"):
        sample_elevation_m(missing, 10.0, 10.0)
    with pytest.raises(ValueError, match="no elevation"):
        sample_elevation_m(missing, 5.0, 10.0)

    # A sample of its own, and one next to it on a line of the grid, are still read.
    assert sample_elevation_m(missing, 0.0, 0.0) == 0.0
    assert sample_elevation_m(missing, 0.0, 10.0) == 0.0
    assert sample_elevation_m(missing, 10.0, 0.0) == 0.0

    # Without the mark the same table holds an ordinary height of −9,999 m.
    assert sample_elevation_m(DemGrid(elevations_m, (0.0, 0.0), 10.0), 10.0, 10.0) == -9999.0

    # A path across the missing sample is refused; one beside it is read.
    with pytest.raises(ValueError, match="no elevation"):
        terrain_los_loss(missing, (0.0, 10.0, 25.0), (20.0, 10.0, 25.0), S_BAND_HZ)
    beside = terrain_los_loss(missing, (0.0, 0.0, 25.0), (20.0, 0.0, 25.0), S_BAND_HZ)

    assert beside.is_los is True


# ---------------------------------------------------------------------------
# The grid keeps its own copy of the ground, and refuses what is not a grid
# ---------------------------------------------------------------------------


def test_the_grid_keeps_its_own_copy_of_the_ground_which_the_caller_cannot_change() -> None:
    elevations_m = np.zeros((3, 101))
    grid = DemGrid(elevations_m, (0.0, 0.0), 10.0)

    # The caller goes on to use its own table for something else.
    elevations_m[:, :] = 999.0

    assert grid.elevations_m is not elevations_m
    assert sample_elevation_m(grid, 500.0, 10.0) == 0.0
    assert not grid.elevations_m.flags.writeable
    assert grid.origin_xy_m == (0.0, 0.0)
    assert grid.step_m == 10.0
    assert grid.nodata is None

    with pytest.raises(ValueError):
        grid.elevations_m[0, 0] = 999.0
    with pytest.raises(FrozenInstanceError):
        grid.step_m = 5.0  # type: ignore[misc]


def test_two_grids_are_equal_when_their_ground_and_their_settings_are() -> None:
    first = DemGrid(np.array([[0.0, 5.0]]), (0.0, 0.0), 10.0, nodata=-9999.0)

    assert first == DemGrid(np.array([[0.0, 5.0]]), (0.0, 0.0), 10.0, nodata=-9999.0)
    assert first != DemGrid(np.array([[0.0, 6.0]]), (0.0, 0.0), 10.0, nodata=-9999.0)
    assert first != DemGrid(np.array([[0.0, 5.0]]), (5.0, 0.0), 10.0, nodata=-9999.0)
    assert first != DemGrid(np.array([[0.0, 5.0]]), (0.0, 0.0), 20.0, nodata=-9999.0)
    assert first != DemGrid(np.array([[0.0, 5.0]]), (0.0, 0.0), 10.0)
    assert first != "a grid"
    # Equal grids hash alike, so a grid can be kept in a set or a dictionary.
    assert len({first, DemGrid(np.array([[0.0, 5.0]]), (0.0, 0.0), 10.0, nodata=-9999.0)}) == 1


@pytest.mark.parametrize(
    ("elevations_m", "complaint"),
    [
        pytest.param(5.0, "two-dimensional", id="one height"),
        pytest.param(np.zeros(5), "two-dimensional", id="a line of samples"),
        pytest.param(np.zeros((2, 2, 2)), "two-dimensional", id="a stack of grids"),
        pytest.param(np.zeros((0, 4)), "one row and one column", id="no rows"),
        pytest.param(np.zeros((4, 0)), "one row and one column", id="no columns"),
        pytest.param([[0.0], []], "two-dimensional", id="rows of different lengths"),
        pytest.param(np.array([[0.0, math.nan]]), "must be finite", id="a height that is not one"),
        pytest.param(np.array([[0.0, math.inf]]), "must be finite", id="an endless height"),
        pytest.param([[True, False]], "table of numbers", id="booleans for heights"),
        pytest.param([["1.0", "2.0"]], "table of numbers", id="text for heights"),
        pytest.param(np.array([[1.0 + 2.0j]]), "table of numbers", id="complex heights"),
        pytest.param(np.ma.masked_array([[0.0, 5.0]], mask=[[False, True]]), "nodata", id="a mask"),
    ],
)
def test_a_table_that_is_not_one_of_finite_heights_is_refused(
    elevations_m: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        DemGrid(elevations_m, (0.0, 0.0), 10.0)


@pytest.mark.parametrize(
    ("step_m", "complaint"),
    [
        pytest.param(0.0, "step_m must be greater than zero", id="no spacing"),
        pytest.param(-1.0, "step_m must be greater than zero", id="a negative spacing"),
        pytest.param(math.nan, "step_m must be finite", id="a spacing that is not one"),
        pytest.param(math.inf, "step_m must be finite", id="an endless spacing"),
        pytest.param(True, "step_m must be a number", id="a bool for a spacing"),
        pytest.param("10", "step_m must be a number", id="text for a spacing"),
    ],
)
def test_a_grid_without_a_spacing_between_its_samples_is_refused(
    step_m: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        DemGrid(np.zeros((3, 3)), (0.0, 0.0), step_m)


@pytest.mark.parametrize(
    ("origin_xy_m", "complaint"),
    [
        pytest.param(5.0, "origin_xy_m must be a pair", id="one coordinate"),
        pytest.param((0.0,), "origin_xy_m must be a pair", id="a lone coordinate"),
        pytest.param((0.0, 0.0, 0.0), "origin_xy_m must be a pair", id="three coordinates"),
        pytest.param((math.nan, 0.0), "origin_xy_m must be finite", id="a coordinate not one"),
        pytest.param((0.0, math.inf), "origin_xy_m must be finite", id="an endless coordinate"),
        pytest.param((True, 0.0), "origin_xy_m must be a number", id="a bool"),
    ],
)
def test_a_grid_whose_origin_is_not_a_pair_of_finite_numbers_is_refused(
    origin_xy_m: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        DemGrid(np.zeros((3, 3)), origin_xy_m, 10.0)


@pytest.mark.parametrize(
    ("nodata", "complaint"),
    [
        pytest.param(math.nan, "nodata must be finite", id="a nan for the missing"),
        pytest.param(math.inf, "nodata must be finite", id="an inf for the missing"),
        pytest.param(True, "nodata must be a number", id="a bool for the missing"),
        pytest.param("none", "nodata must be a number", id="text for the missing"),
    ],
)
def test_a_mark_for_missing_samples_that_is_not_a_finite_number_is_refused(
    nodata: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        DemGrid(np.zeros((3, 3)), (0.0, 0.0), 10.0, nodata)


# ---------------------------------------------------------------------------
# What a path is refused for
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("endpoint", ["tx_pos_m", "rx_pos_m"])
@pytest.mark.parametrize(
    ("x_m", "y_m"), [(-1.0, 10.0), (1001.0, 10.0), (500.0, -1.0), (500.0, 21.0)]
)
def test_an_endpoint_outside_the_grid_is_refused(endpoint: str, x_m: float, y_m: float) -> None:
    with pytest.raises(ValueError, match="outside"):
        profile(land(), **{endpoint: (x_m, y_m, 25.0)})


@pytest.mark.parametrize(
    ("setting", "value", "complaint"),
    [
        pytest.param("freq_hz", 0.0, "freq_hz must be greater than zero", id="no frequency"),
        pytest.param("freq_hz", -2.0e9, "freq_hz must be greater than zero", id="a negative one"),
        pytest.param("freq_hz", math.nan, "freq_hz must be finite", id="a frequency not one"),
        pytest.param("freq_hz", True, "freq_hz must be a number", id="a bool for a frequency"),
        pytest.param("num_samples", 1, "num_samples must be at least 2", id="one sample"),
        pytest.param("num_samples", 0, "num_samples must be at least 2", id="no samples"),
        pytest.param("num_samples", -5, "num_samples must be at least 2", id="negative samples"),
        pytest.param("num_samples", 2.5, "num_samples must be a whole number", id="a fraction"),
        pytest.param("num_samples", 64.0, "num_samples must be a whole number", id="a float"),
        pytest.param("num_samples", True, "num_samples must be a whole number", id="a bool"),
        pytest.param(
            "k_factor", 0.0, "k_factor must be greater than zero", id="a flat Earth of no size"
        ),
        pytest.param("k_factor", -1.0, "k_factor must be greater than zero", id="a negative Earth"),
        pytest.param("k_factor", math.inf, "k_factor must be finite", id="an endless Earth"),
        pytest.param("k_factor", False, "k_factor must be a number", id="a bool for the Earth"),
    ],
)
def test_a_path_with_an_invalid_setting_is_refused(
    setting: str, value: Any, complaint: str
) -> None:
    with pytest.raises(ValueError, match=complaint):
        profile(land(), **{setting: value})


@pytest.mark.parametrize(
    "tx_pos_m",
    [
        pytest.param((0.0, 10.0), id="a place without a height"),
        pytest.param((0.0, 10.0, 25.0, 1.0), id="four coordinates"),
        pytest.param((math.nan, 10.0, 25.0), id="a height that is not one"),
        pytest.param((0.0, math.inf, 25.0), id="an endless place"),
        pytest.param(5.0, id="a number"),
        pytest.param("here", id="text"),
        pytest.param(None, id="nothing"),
    ],
)
def test_an_endpoint_that_is_not_a_place_with_a_height_is_refused(tx_pos_m: Any) -> None:
    with pytest.raises(ValueError, match="tx_pos_m must be a finite vector of three components"):
        terrain_los_loss(land(), tx_pos_m, RECEIVER_M, S_BAND_HZ)


def test_two_antennas_at_the_same_place_have_no_path_between_them() -> None:
    with pytest.raises(ValueError, match="tx_pos_m and rx_pos_m must not stand at the same place"):
        terrain_los_loss(land(), (500.0, 10.0, 25.0), (500.0, 10.0, 45.0), S_BAND_HZ)


def test_the_ground_must_be_a_dem_grid() -> None:
    table = np.zeros((3, 101))

    with pytest.raises(ValueError, match="grid must be a DemGrid"):
        terrain_los_loss(table, TRANSMITTER_M, RECEIVER_M, S_BAND_HZ)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# The modules keep to mathematics
# ---------------------------------------------------------------------------

#: What neither module may contain: a clock, a source of unseeded numbers, and a call to Python's
#: own ``hash``, which is salted afresh in every process (the method ``__hash__`` is not that).
SALTED_OR_UNSEEDED = (
    "time.time",
    "datetime.now",
    "perf_counter",
    r"random\.",
    r"np\.random",
    r"(?<![\w.])hash\(",
)


def test_neither_module_reads_a_clock_draws_an_unseeded_number_or_uses_a_salted_hash() -> None:
    for module in (military_ew, terrain_dem):
        source = inspect.getsource(module)

        for forbidden in SALTED_OR_UNSEEDED:
            assert re.search(forbidden, source) is None, (module.__name__, forbidden)
