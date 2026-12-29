"""Pure mathematics of electronic warfare: the bands jammers fill, the spread spectrum that
outlasts them, and a radiometer's chance of finding a signal.

Every function here is a pure function of its arguments and, where it has one, of the simulation
time. Nothing in the module reads a clock, draws from a generator of random numbers or keeps state
between calls, so a jammer's band at an instant is the same whenever and wherever it is asked for,
and two radios that share a seed hop alike in every run (AGENTS.md rule 2). An argument that is not
what a function needs — a ``bool``, a text, a number that is not finite, a bandwidth of nothing —
is refused with ``ValueError``, naming the argument.

Three kinds of jammer
---------------------
* *Sweep*: :func:`sweep_jammer_band` fills a band of a fixed width whose place rises across a
  wider band, and returns to the bottom of it once per period.
* *Reactive*: :func:`reactive_jammer_active` says whether a jammer that acts on what it hears is on
  the air: from a reaction delay after a signal was detected, for as long as it dwells.
* *Follower*: :func:`follower_jammer_band` fills a band of a fixed width about the place a jammer
  believes a detected signal to be, which a tracking error away from where the signal is.

Spread spectrum
---------------
A frequency hopper (:func:`fhss_channel_hz`) calls on one of ``num_channels`` channels of its band
in each slot, and which one follows from the seed and the slot alone. The share of its channels a
jammer holds is :func:`fhss_collision_probability`. A direct sequence spreads each symbol over
chips, and gains their ratio in decibels (:func:`dsss_processing_gain_db`).

Low probability of intercept
----------------------------
:func:`lpi_detection_probability` is the chance that a radiometer — a receiver that measures the
power in its band without knowing the signal's form — reports a signal. It follows from the
signal-to-noise ratio the signal delivers and the time-bandwidth product the radiometer integrates
over.
"""

from __future__ import annotations

import hashlib
import math
import numbers
from statistics import NormalDist
from typing import Any

#: A sweep this close to the end of its period is read as at the start of the next. A step of one
#: period, repeated in floating point, lands a few units of the last digit to either side of the
#: fly-back; the start of a period is what a run that steps by whole periods must see.
_AT_RETURN_TOLERANCE = 1e-9
#: The integrated signal beyond which a radiometer's detection probability is 1.0 to every digit
#: that a float holds: ``Q`` of an argument less than this.
_CERTAIN_DETECTION = 40.0


def _number(value: Any, name: str) -> float:
    """``value`` as a finite number; ``ValueError`` when it is not one — a ``bool``, a text, or a
    number that is not finite."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a number, not {type(value).__name__}")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be finite, not {value}") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, not {number}")
    return number


def _greater_than_zero(value: Any, name: str) -> float:
    """``value`` as a finite number above zero; ``ValueError`` otherwise."""
    number = _number(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} must be greater than zero, not {number}")
    return number


def _instant(value: Any, name: str) -> float:
    """``value`` as an instant of the run: a finite number no earlier than the run's start."""
    number = _number(value, name)
    if number < 0.0:
        raise ValueError(f"{name} must not be negative, not {number}")
    return number


def _whole(value: Any, name: str) -> int:
    """``value`` as a whole number, which a ``bool`` is not; ``ValueError`` otherwise."""
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{name} must be a whole number, not {type(value).__name__}")
    return int(value)


def _band(band_low_hz: Any, band_high_hz: Any) -> tuple[float, float]:
    """The edges of a band in hertz: two finite numbers, the lower one not below zero hertz, with
    something between them; ``ValueError`` otherwise."""
    low_hz = _number(band_low_hz, "band_low_hz")
    high_hz = _number(band_high_hz, "band_high_hz")
    if low_hz < 0.0:
        raise ValueError(f"band_low_hz must not be negative, not {low_hz}")
    if high_hz <= low_hz:
        raise ValueError(
            f"band_high_hz must be greater than band_low_hz, not {high_hz} and {low_hz}"
        )
    return low_hz, high_hz


# ---------------------------------------------------------------------------
# Jammers and the bands they fill
# ---------------------------------------------------------------------------


def sweep_jammer_band(
    sim_time_s: float,
    *,
    band_low_hz: float,
    band_high_hz: float,
    sweep_bandwidth_hz: float,
    sweep_period_s: float,
) -> tuple[float, float]:
    """The band a sweep jammer fills at ``sim_time_s``: ``(low, high)`` in hertz.

    The jammer emits a band ``sweep_bandwidth_hz`` wide whose place rises at a constant rate from
    the bottom of ``[band_low_hz, band_high_hz]`` towards its top, and returns to the bottom the
    moment ``sweep_period_s`` has passed: a sawtooth. The swept band is strictly inside the band's
    limits at every instant. It sets out from the least distance a number can hold above
    ``band_low_hz``, and its upper edge stops as far below ``band_high_hz``: the narrowest gaps
    there can be, so that the sweep covers the band as fully as a sweep can that never reaches its
    edges. A window as wide as the band cannot be strictly inside it; that one fills the band and
    does not move.

    ``ValueError`` for an instant before the start of the run, a band that is empty or lies below
    zero hertz, a width that is not above zero or is wider than the band, and a period that is not
    above zero.
    """
    now = _instant(sim_time_s, "sim_time_s")
    band_low_hz, band_high_hz = _band(band_low_hz, band_high_hz)
    sweep_bandwidth_hz = _greater_than_zero(sweep_bandwidth_hz, "sweep_bandwidth_hz")
    sweep_period_s = _greater_than_zero(sweep_period_s, "sweep_period_s")
    if sweep_bandwidth_hz > band_high_hz - band_low_hz:
        raise ValueError(
            f"sweep_bandwidth_hz must not exceed the width of the band, not {sweep_bandwidth_hz}"
        )

    # How far the sweep has got through its period, from 0 at the bottom to 1 at the top.
    phase = math.fmod(now, sweep_period_s) / sweep_period_s
    if phase >= 1.0 - _AT_RETURN_TOLERANCE:
        phase = 0.0
    # Where the window's lower edge can stand: one step above the bottom of the band, and below
    # the place from which its upper edge would reach the top of it.
    bottom_hz = math.nextafter(band_low_hz, band_high_hz)
    stop_hz = math.nextafter(band_high_hz - sweep_bandwidth_hz, band_low_hz)
    if stop_hz < bottom_hz:
        return band_low_hz, band_high_hz
    low_hz = min(max(bottom_hz + phase * (stop_hz - bottom_hz), bottom_hz), stop_hz)
    return low_hz, min(low_hz + sweep_bandwidth_hz, math.nextafter(band_high_hz, band_low_hz))


def reactive_jammer_active(
    sim_time_s: float,
    *,
    signal_detected_at_s: float,
    reaction_delay_s: float,
    dwell_s: float,
) -> bool:
    """Whether a reactive jammer is on the air at ``sim_time_s``.

    The jammer heard a signal at ``signal_detected_at_s`` and needs ``reaction_delay_s`` to react.
    It is on the air from the instant its reaction ends until the instant a dwell of ``dwell_s``
    ends after that, and at no other time: from ``signal_detected_at_s + reaction_delay_s``
    included to ``signal_detected_at_s + reaction_delay_s + dwell_s`` excluded.

    ``ValueError`` for an instant before the start of the run, a delay that is negative, and a
    dwell that is not above zero.
    """
    now = _instant(sim_time_s, "sim_time_s")
    signal_detected_at_s = _instant(signal_detected_at_s, "signal_detected_at_s")
    reaction_delay_s = _instant(reaction_delay_s, "reaction_delay_s")
    dwell_s = _greater_than_zero(dwell_s, "dwell_s")
    starts_at_s = signal_detected_at_s + reaction_delay_s
    return starts_at_s <= now < starts_at_s + dwell_s


def follower_jammer_band(
    detected_center_hz: float, *, jam_bandwidth_hz: float, tracking_error_hz: float = 0.0
) -> tuple[float, float]:
    """The band a follower jammer fills: ``jam_bandwidth_hz`` wide, in hertz, about the place it
    believes a signal to be.

    The signal was detected at ``detected_center_hz``; the jammer centres its band
    ``tracking_error_hz`` from there, which is nothing unless a tracking error is given.

    ``ValueError`` for a centre that is not above zero hertz, a width that is not above zero, and
    a tracking error that is not a finite number.
    """
    detected_center_hz = _greater_than_zero(detected_center_hz, "detected_center_hz")
    jam_bandwidth_hz = _greater_than_zero(jam_bandwidth_hz, "jam_bandwidth_hz")
    tracking_error_hz = _number(tracking_error_hz, "tracking_error_hz")
    believed_hz = detected_center_hz + tracking_error_hz
    return believed_hz - jam_bandwidth_hz / 2.0, believed_hz + jam_bandwidth_hz / 2.0


# ---------------------------------------------------------------------------
# Frequency-hopping spread spectrum
# ---------------------------------------------------------------------------


def fhss_channel_hz(
    slot_index: int, *, seed: int, band_low_hz: float, band_high_hz: float, num_channels: int
) -> float:
    """Where a frequency hopper calls in slot ``slot_index``: the centre of one of the
    ``num_channels`` channels of ``[band_low_hz, band_high_hz]``, in hertz, strictly inside it.

    Which channel is drawn from a SHA-256 of the seed and the slot, as the first eight bytes of
    the digest read as a whole number, taken modulo the number of channels — the rule a random
    stream of the platform is seeded by. Nothing else enters, so the hop is the same in every call,
    in every process and whatever has been asked for before it. The seed and the slot choose one
    of a band's ``num_channels`` channels; in another band with as many channels they choose the
    channel of the same number there.

    ``ValueError`` for a slot before the start of the run, a seed or a channel count that is not a
    whole number, a channel count below 1, and a band that is empty or lies below zero hertz.
    """
    slot = _whole(slot_index, "slot_index")
    seed = _whole(seed, "seed")
    channels = _whole(num_channels, "num_channels")
    if channels < 1:
        raise ValueError(f"num_channels must be at least 1, not {num_channels}")
    if slot < 0:
        raise ValueError(f"slot_index must not be negative, not {slot}")
    band_low_hz, band_high_hz = _band(band_low_hz, band_high_hz)

    digest = hashlib.sha256(f"{seed}:{slot}".encode("ascii")).digest()
    channel = int.from_bytes(digest[:8], "big") % channels
    channel_hz = (band_high_hz - band_low_hz) / channels
    centre_hz = band_low_hz + (channel + 0.5) * channel_hz
    # Held strictly inside the band where a channel is narrower than the precision of the band.
    lowest_hz = math.nextafter(band_low_hz, band_high_hz)
    highest_hz = math.nextafter(band_high_hz, band_low_hz)
    return min(max(centre_hz, lowest_hz), highest_hz)


def fhss_collision_probability(num_channels: int, jammed_channels: int) -> float:
    """The share of a hopper's channels a jammer holds, which is the chance that a hop lands on a
    jammed one: ``min(1.0, max(0.0, jammed_channels / num_channels))``.

    A count of jammed channels below zero jams nothing and one above the number of channels jams
    everything. ``ValueError`` for a channel count below 1, and for either count that is not a
    whole number.
    """
    channels = _whole(num_channels, "num_channels")
    jammed = _whole(jammed_channels, "jammed_channels")
    if channels < 1:
        raise ValueError(f"num_channels must be at least 1, not {num_channels}")
    if jammed <= 0:
        return 0.0
    if jammed >= channels:
        return 1.0
    return jammed / channels


# ---------------------------------------------------------------------------
# Direct-sequence spread spectrum
# ---------------------------------------------------------------------------


def dsss_processing_gain_db(chip_rate_hz: float, symbol_rate_hz: float) -> float:
    """How much a direct sequence raises a signal above interference and noise, in decibels:
    ``10 * log10(chip_rate_hz / symbol_rate_hz)``, the ratio of the chips a symbol is spread over
    to the symbols themselves.

    A symbol is spread over at least one chip, so the gain is never below zero.
    ``ValueError`` for a chip rate below the symbol rate, and for a rate that is not above zero.
    """
    chip_rate_hz = _greater_than_zero(chip_rate_hz, "chip_rate_hz")
    symbol_rate_hz = _greater_than_zero(symbol_rate_hz, "symbol_rate_hz")
    if chip_rate_hz < symbol_rate_hz:
        raise ValueError("chip_rate_hz must be greater than or equal to symbol_rate_hz")
    return 10.0 * math.log10(chip_rate_hz / symbol_rate_hz)


# ---------------------------------------------------------------------------
# Low probability of intercept
# ---------------------------------------------------------------------------


def lpi_detection_probability(
    rx_snr_db: float,
    integration_time_s: float,
    bandwidth_hz: float,
    *,
    false_alarm_rate: float = 1e-6,
) -> float:
    """The chance that a radiometer reports a signal received ``rx_snr_db`` decibels above the
    noise, in ``[0.0, 1.0]``.

    A radiometer measures the power that arrives in ``bandwidth_hz`` over ``integration_time_s``
    and reports a signal when it exceeds a threshold set so that it wrongly reports one in
    ``1 / false_alarm_rate`` attempts. With ``Q`` the tail of the standard normal distribution,

    .. code-block:: text

        P_d = Q(Q^-1(P_fa) - sqrt(T * B) * SNR)

    after Edell's model of the radiometer: the tail beyond the threshold, moved down by the signal
    once it has been integrated over the time-bandwidth product ``T * B``. The probability rises
    with the signal, with the integration time and with the bandwidth, and with no signal at all
    it is the false alarm rate.

    ``ValueError`` for a signal-to-noise ratio that is not a finite number, an integration time or
    a bandwidth that is not above zero, and a false alarm rate that is not strictly between 0 and
    1.
    """
    snr_db = _number(rx_snr_db, "rx_snr_db")
    integration_time_s = _greater_than_zero(integration_time_s, "integration_time_s")
    bandwidth_hz = _greater_than_zero(bandwidth_hz, "bandwidth_hz")
    false_alarm_rate = _number(false_alarm_rate, "false_alarm_rate")
    if not 0.0 < false_alarm_rate < 1.0:
        raise ValueError(
            f"false_alarm_rate must lie strictly between 0 and 1, not {false_alarm_rate}"
        )

    # The threshold in standard deviations of the noise: the argument beyond which the tail of
    # the normal distribution holds the false alarm rate.
    threshold = -NormalDist().inv_cdf(false_alarm_rate)
    # sqrt(T * B) as two square roots multiplied: their product neither overflows nor vanishes
    # where T * B itself would.
    time_bandwidth = math.sqrt(integration_time_s) * math.sqrt(bandwidth_hz)
    if time_bandwidth == 0.0:
        return false_alarm_rate
    decades = snr_db / 10.0
    if decades <= 308.0:
        snr = 10.0**decades
        if snr == 0.0:
            # No signal a float can hold: the radiometer reports noise alone, and the chance of
            # that is the false alarm rate exactly.
            return false_alarm_rate
        integrated_snr = time_bandwidth * snr
    else:
        # More signal than a float holds as a ratio: the product is found from its logarithm.
        logarithm = decades * math.log(10.0) + math.log(time_bandwidth)
        if logarithm > math.log(_CERTAIN_DETECTION):
            return 1.0
        integrated_snr = math.exp(logarithm)
    return 0.5 * math.erfc((threshold - integrated_snr) / math.sqrt(2.0))
