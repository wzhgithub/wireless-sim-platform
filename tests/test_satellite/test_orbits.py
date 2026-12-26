"""The mathematics of orbits (``wsim.engine_ref.orbits``), set against what 3GPP publishes.

What passes the model is what the owner set as the pass (Q49, ADR-0015 "What counts as checked"):
the propagation delay within one percent, and, for the link budget of a later milestone, the median
of the coupling loss within 2 dB. The delay figures are these:

* TR 38.811 Table 5.3.4.1-1: the slant range and the one-way delay to a gateway at 5°
  and to a terminal at 10°, the distance at the zenith, and the delays of both payloads on the
  path between a gateway and a terminal;
* TR 38.821 Table 4.2-2 and Table 7.1-1: the round trip of a `Transparent Payload` whose two
  links are seen at one elevation.

The `Carrier Doppler Shift` is not part of the pass. It is set beside TR 38.811 Table
5.3.4.3.2-7 all the same — 48 kHz and 544 Hz/s at 600 km, 40 kHz and 180 Hz/s at 1,500 km, and
15 kHz and 6 Hz/s at 10,000 km — and held to half a unit of the last digit the report prints, for
each of its figures but one: the variation at 1,500 km, which the model gives as 180.7 Hz/s where
the report prints 180, and which is held to one percent. Each figure is read as the report
computes it: the shift at the rise for a terminal that closes the range fastest, and the steepest
change between two samples a minute apart, where the shift crosses zero.

The rest is what the mathematics must hold to on its own: a circular orbit is a circle, the Earth
turns once a sidereal day, the frame of a place has east, north and up where the engine's antennas
expect them, and every quantity is a function of its arguments alone.
"""

from __future__ import annotations

import inspect
import math

import numpy as np
import pytest

from wsim.contracts.constellation import OrbitalShell
from wsim.engine_ref import orbits
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    EARTH_SIDEREAL_DAY_S,
    SatelliteState,
    carrier_doppler_shift_hz,
    circular_orbit_state,
    earth_fixed_to_inertial,
    earth_rotation_angle_rad,
    elevation_deg,
    ground_position_m,
    inertial_to_earth_fixed,
    initial_phase_deg,
    is_visible,
    line_of_sight_is_clear,
    link_geometry,
    local_axes,
    one_way_delay_s,
    orbital_period_s,
    orbital_speed_mps,
    plane_raan_deg,
    satellite_state,
    slant_range_m,
    slant_range_m_at_elevation,
    to_local_frame,
    transparent_payload_round_trip_s,
)
from wsim.engine_ref.physics import boresight_vector

SPEED_OF_LIGHT_MPS = 299_792_458.0
S_BAND_HZ = 2e9
PARK = (30.0, 120.0)
NORTH_POLE = (90.0, 0.0)


def relative_error(actual: float, published: float) -> float:
    return abs(actual - published) / abs(published)


def shell(**fields: object) -> OrbitalShell:
    defaults: dict[str, object] = {
        "shell_id": "shell-1",
        "altitude_km": 550.0,
        "inclination_deg": 53.0,
        "plane_count": 72,
        "satellites_per_plane": 22,
    }
    return OrbitalShell.model_validate({**defaults, **fields})


def satellite_at_elevation(
    altitude_m: float, elevation_deg_seen: float, place: tuple[float, float]
) -> np.ndarray:
    """A satellite of ``altitude_m`` that ``place`` sees at ``elevation_deg_seen``, to the north.

    It is placed from the central angle between the place and the point beneath the satellite,
    which is the geometry of the triangle place–centre–satellite, and not from a slant range: so
    the slant range the model reads off it is found independently of the closed form.
    """
    gamma = math.acos(
        EARTH_RADIUS_M / (EARTH_RADIUS_M + altitude_m) * math.cos(math.radians(elevation_deg_seen))
    ) - math.radians(elevation_deg_seen)
    _, north, up = local_axes(*place)
    return (EARTH_RADIUS_M + altitude_m) * (math.sin(gamma) * north + math.cos(gamma) * up)


# ---------------------------------------------------------------------------
# TR 38.811 Table 5.3.4.1-1: slant ranges and delays, at each elevation and for each
# payload
# ---------------------------------------------------------------------------

#: TR 38.811 Table 5.3.4.1-1, for each altitude in km: the distances in km and the
#: delays in ms the report prints. Its gateway stands at 5° of elevation and its terminal at 10°,
#: or at the zenith. At the zenith the report prints the distance to the terminal, and its delay
#: for the orbit at 10,000 km alone; a delay is a distance over the speed of light, so the two low
#: orbits have 2 ms and 5 ms.
TR_38_811_PROPAGATION_DELAYS: dict[float, dict[str, float]] = {
    600.0: {
        "gateway_km": 2329.01,
        "gateway_ms": 7.763,
        "terminal_km": 1932.24,
        "terminal_ms": 6.440,
        "zenith_km": 600.0,
        "zenith_ms": 2.0,
        "transparent_one_way_km": 4261.2,
        "transparent_one_way_ms": 14.204,
        "transparent_round_trip_km": 8522.5,
        "transparent_round_trip_ms": 28.408,
        "regenerative_one_way_km": 1932.24,
        "regenerative_one_way_ms": 6.44,
        "regenerative_round_trip_km": 3864.48,
        "regenerative_round_trip_ms": 12.88,
    },
    1500.0: {
        "gateway_km": 4101.6,
        "gateway_ms": 13.672,
        "terminal_km": 3647.5,
        "terminal_ms": 12.158,
        "zenith_km": 1500.0,
        "zenith_ms": 5.0,
        "transparent_one_way_km": 7749.2,
        "transparent_one_way_ms": 25.83,
        "transparent_round_trip_km": 15498.4,
        "transparent_round_trip_ms": 51.661,
        "regenerative_one_way_km": 3647.5,
        "regenerative_one_way_ms": 12.16,
        "regenerative_round_trip_km": 7295.0,
        "regenerative_round_trip_ms": 24.32,
    },
    10000.0: {
        "gateway_km": 14539.4,
        "gateway_ms": 48.464,
        "terminal_km": 14018.16,
        "terminal_ms": 46.727,
        "zenith_km": 10000.0,
        "zenith_ms": 33.333,
        "transparent_one_way_km": 28557.6,
        "transparent_one_way_ms": 95.192,
        "transparent_round_trip_km": 57115.2,
        "transparent_round_trip_ms": 190.38,
        "regenerative_one_way_km": 14018.16,
        "regenerative_one_way_ms": 46.73,
        "regenerative_round_trip_km": 28036.32,
        "regenerative_round_trip_ms": 93.45,
    },
}

#: The three elevations the report tabulates, and the row each is read from.
TR_38_811_ELEVATIONS = (
    pytest.param(5.0, "gateway_km", "gateway_ms", id="a gateway at 5 degrees"),
    pytest.param(10.0, "terminal_km", "terminal_ms", id="a terminal at 10 degrees"),
    pytest.param(90.0, "zenith_km", "zenith_ms", id="the zenith"),
)


@pytest.mark.parametrize(("elevation_deg_seen", "range_key", "delay_key"), TR_38_811_ELEVATIONS)
@pytest.mark.parametrize("altitude_km", sorted(TR_38_811_PROPAGATION_DELAYS))
def test_the_slant_range_and_the_delay_are_3gpps_at_each_elevation_it_tabulates(
    altitude_km: float, elevation_deg_seen: float, range_key: str, delay_key: str
) -> None:
    printed = TR_38_811_PROPAGATION_DELAYS[altitude_km]

    slant_range = slant_range_m_at_elevation(altitude_km * 1000.0, elevation_deg_seen)

    assert relative_error(slant_range / 1000.0, printed[range_key]) < 0.01
    assert relative_error(one_way_delay_s(slant_range) * 1000.0, printed[delay_key]) < 0.01


@pytest.mark.parametrize("altitude_km", sorted(TR_38_811_PROPAGATION_DELAYS))
def test_a_satellite_placed_at_ten_degrees_is_at_the_slant_range_the_report_gives(
    altitude_km: float,
) -> None:
    """The closed form and the geometry of a place agree. A satellite placed at 10° from the
    triangle of the place, the centre of the Earth and the satellite is at the table's range,
    and it is at 10° for the place, whichever way each is computed."""
    printed = TR_38_811_PROPAGATION_DELAYS[altitude_km]
    satellite = satellite_at_elevation(altitude_km * 1000.0, 10.0, PARK)

    assert elevation_deg(satellite, *PARK) == pytest.approx(10.0, abs=1e-9)
    assert slant_range_m(satellite, *PARK) == pytest.approx(
        slant_range_m_at_elevation(altitude_km * 1000.0, 10.0), rel=1e-9
    )
    assert relative_error(slant_range_m(satellite, *PARK) / 1000.0, printed["terminal_km"]) < 0.01
    assert (
        relative_error(
            one_way_delay_s(slant_range_m(satellite, *PARK)) * 1000.0, printed["terminal_ms"]
        )
        < 0.01
    )


@pytest.mark.parametrize("altitude_km", sorted(TR_38_811_PROPAGATION_DELAYS))
def test_from_a_gateway_at_five_degrees_to_a_terminal_at_ten_the_delays_of_both_payloads_are_3gpps(
    altitude_km: float,
) -> None:
    """The report's reference case: a gateway at 5° and a terminal at 10°. A `Transparent Payload`
    makes one radio path of its `Service Link` and its `Feeder Link`, so its one-way delay runs
    from the gateway to the terminal through the satellite and its round trip crosses that path
    twice. A `Regenerative Payload` carries the `Base Station`, so its round trip crosses the
    `Service Link` twice and no `Feeder Link`."""
    printed = TR_38_811_PROPAGATION_DELAYS[altitude_km]
    service_m = slant_range_m_at_elevation(altitude_km * 1000.0, 10.0)
    feeder_m = slant_range_m_at_elevation(altitude_km * 1000.0, 5.0)
    service_ms = float(one_way_delay_s(service_m)) * 1000.0
    feeder_ms = float(one_way_delay_s(feeder_m)) * 1000.0

    assert relative_error((service_m + feeder_m) / 1000.0, printed["transparent_one_way_km"]) < 0.01
    assert relative_error(service_ms + feeder_ms, printed["transparent_one_way_ms"]) < 0.01
    assert (
        relative_error(2.0 * (service_m + feeder_m) / 1000.0, printed["transparent_round_trip_km"])
        < 0.01
    )
    assert (
        relative_error(
            transparent_payload_round_trip_s(service_m, feeder_m) * 1000.0,
            printed["transparent_round_trip_ms"],
        )
        < 0.01
    )
    assert relative_error(service_m / 1000.0, printed["regenerative_one_way_km"]) < 0.01
    assert relative_error(service_ms, printed["regenerative_one_way_ms"]) < 0.01
    assert relative_error(2.0 * service_m / 1000.0, printed["regenerative_round_trip_km"]) < 0.01
    assert relative_error(2.0 * service_ms, printed["regenerative_round_trip_ms"]) < 0.01


def test_a_delay_is_a_range_over_the_speed_of_light() -> None:
    assert one_way_delay_s(SPEED_OF_LIGHT_MPS) == 1.0
    assert one_way_delay_s(0.0) == 0.0


# ---------------------------------------------------------------------------
# TR 38.821 Table 4.2-2 and Table 7.1-1: the round trip of a transparent payload
# ---------------------------------------------------------------------------


def transparent_round_trip_ms(altitude_km: float, elevation_deg_seen: float) -> float:
    """The round trip of a `Transparent Payload` whose two links are both seen at one elevation."""
    slant_range = slant_range_m_at_elevation(altitude_km * 1000.0, elevation_deg_seen)
    return float(transparent_payload_round_trip_s(slant_range, slant_range)) * 1000.0


def test_the_round_trip_of_a_transparent_payload_is_3gpps_at_each_altitude() -> None:
    """A `Transparent Payload` makes one radio path of its `Service Link` and its `Feeder Link`,
    so a round trip crosses both twice: it is shortest with both links at the zenith and longest
    with both at 10°."""
    # From the geostationary orbit: 477.48 ms to 541.46 ms.
    assert relative_error(transparent_round_trip_ms(35786.0, 90.0), 477.48) < 0.01
    assert relative_error(transparent_round_trip_ms(35786.0, 10.0), 541.46) < 0.01
    # From 600 km: 8 ms to 25.77 ms.
    assert relative_error(transparent_round_trip_ms(600.0, 90.0), 8.0) < 0.01
    assert relative_error(transparent_round_trip_ms(600.0, 10.0), 25.77) < 0.01
    # From 1,200 km: at most 41.77 ms.
    assert relative_error(transparent_round_trip_ms(1200.0, 10.0), 41.77) < 0.01


# ---------------------------------------------------------------------------
# TR 38.811 Table 5.3.4.3.2-7: the Doppler shift at 2 GHz and its variation
# ---------------------------------------------------------------------------

#: What TR 38.811 Table 5.3.4.3.2-7 prints for each altitude in km: the maximum `Carrier Doppler
#: Shift` at 2 GHz, in kHz, and the maximum variation of the shift, in Hz/s. Each figure is kept as
#: the report prints it, so that the digit it stops at is not lost: the table prints to the unit.
TR_38_811_DOPPLER: dict[float, tuple[str, str]] = {
    600.0: ("48", "544"),
    1500.0: ("40", "180"),
    10000.0: ("15", "6"),
}


def half_the_last_digit_printed(figure: str) -> float:
    """Half a unit of the last digit ``figure`` is printed to: ``"6"`` gives 0.5, and ``"6.0"``
    would give 0.05. A figure the report prints is the number it rounded to, so the number it
    computed lies within this of it."""
    decimals = len(figure.partition(".")[2])
    return 0.5 * 10.0**-decimals


def pass_sampled_every_minute(altitude_km: float) -> list[SatelliteState]:
    """One satellite from its rise to its setting, sampled a minute apart, as the report's curves
    are drawn. The orbit is polar and the place that watches it is the North Pole: the Earth's
    turning carries no one away who stands on the pole, so the place sees what a receiver fixed
    in the sky sees, which is the geometry the report computes in."""
    altitude_m = altitude_km * 1000.0
    rise_deg = math.degrees(math.asin(EARTH_RADIUS_M / (EARTH_RADIUS_M + altitude_m)))
    samples: list[SatelliteState] = []
    for minute in range(400):
        state = circular_orbit_state(altitude_m, 90.0, 0.0, rise_deg, minute * 60.0)
        if link_geometry(state, *NORTH_POLE).elevation_deg < -1e-6:
            return samples
        samples.append(state)
    raise AssertionError("the satellite never set")


def shift_hz_of(state: SatelliteState, *, terminal_closing_mps: float = 0.0) -> float:
    """The `Carrier Doppler Shift` at 2 GHz the pole reads of ``state``, for a terminal that
    stands still or for one that moves along the line of sight towards the satellite."""
    # The line of sight, as a direction of the frame fixed to the Earth, which is the frame a
    # terminal's velocity is given in.
    sight = state.position_m - ground_position_m(*NORTH_POLE)
    towards = sight / np.linalg.norm(sight)
    geometry = link_geometry(
        state, *NORTH_POLE, terminal_velocity_mps=terminal_closing_mps * towards
    )
    return float(carrier_doppler_shift_hz(geometry.range_rate_mps, S_BAND_HZ))


def steepest_change_between_two_minutes(altitude_km: float) -> float:
    """The greatest fall of the `Carrier Doppler Shift` between two consecutive samples, a minute
    apart, of one pass read from its rise: the report's maximum Doppler shift variation."""
    shifts = [shift_hz_of(state) for state in pass_sampled_every_minute(altitude_km)]
    changes = [(later - earlier) / 60.0 for earlier, later in zip(shifts, shifts[1:], strict=False)]
    return min(changes)


@pytest.mark.parametrize("altitude_km", sorted(TR_38_811_DOPPLER))
def test_the_doppler_shift_at_the_rise_is_3gpps_within_half_its_last_printed_digit(
    altitude_km: float,
) -> None:
    """The report's maximum shift is the shift at the rise, where the range closes fastest, with a
    terminal added that moves at 1,000 km/h towards the satellite. The shift is not part of what
    passes the model (ADR-0015, "What counts as checked"): it is held to half a unit of the digit
    the report prints its figure to."""
    printed_shift_khz, _printed_rate_hz_per_s = TR_38_811_DOPPLER[altitude_km]
    [rise, *_] = pass_sampled_every_minute(altitude_km)

    shift_of_rise_khz = shift_hz_of(rise, terminal_closing_mps=1000.0 / 3.6) / 1000.0

    assert abs(shift_of_rise_khz - float(printed_shift_khz)) <= half_the_last_digit_printed(
        printed_shift_khz
    ), altitude_km


#: The altitudes at which the model gives the report's variation to half a unit of the digit it
#: prints. At 1,500 km it stands at 180.7 Hz/s against the report's 180 — within one percent, and
#: outside half a unit — and has a test of its own, which holds it to one percent.
ALTITUDES_WITHIN_HALF_A_UNIT_OF_THE_PRINTED_VARIATION = (600.0, 10000.0)


@pytest.mark.parametrize("altitude_km", ALTITUDES_WITHIN_HALF_A_UNIT_OF_THE_PRINTED_VARIATION)
def test_the_doppler_variation_between_two_minutes_is_3gpps_within_half_its_last_printed_digit(
    altitude_km: float,
) -> None:
    """The report's maximum variation is the change between two of its samples a minute apart,
    where the shift crosses zero — read that way because that is how the report's curves are drawn
    (ADR-0015, "What counts as checked"). It is negative: the shift falls from the rise to the
    setting. Like the shift, it is not part of the pass and is held to half a unit of the digit
    the report prints."""
    _printed_shift_khz, printed_rate_hz_per_s = TR_38_811_DOPPLER[altitude_km]

    steepest = steepest_change_between_two_minutes(altitude_km)

    assert steepest < 0.0
    assert abs(abs(steepest) - float(printed_rate_hz_per_s)) <= half_the_last_digit_printed(
        printed_rate_hz_per_s
    ), altitude_km


def test_the_doppler_variation_at_1500_km_is_3gpps_within_one_percent() -> None:
    """The one figure of the table the model does not give to half a unit of the digit the report
    prints, so it has a test of its own, at the tolerance it meets. Read as the other two are, the
    model gives 180.7 Hz/s at 1,500 km where the report prints 180. The report rounds its figure
    from curves sampled its own way, and it does not say where its samples fall about the
    crossing: between the least and the most that place can make of the one-minute change lie
    176.5 and 180.8 Hz/s at 1,500 km, and 470.6 and 546.4 Hz/s at 600 km; 544 Hz/s is met to
    half a unit only by a minute centred 4.5 to 5.5 s from the crossing, and 180 Hz/s only by one
    centred 8 to 16.5 s from it, so no one placing gives both of the report's figures to half a
    unit. The shift is not part of the pass
    (ADR-0015). This test holds the figure to one percent and to nothing else: if the reading
    or the model ever came closer to the report, nothing here would fail."""
    printed_rate_hz_per_s = TR_38_811_DOPPLER[1500.0][1]

    steepest = steepest_change_between_two_minutes(1500.0)

    assert steepest < 0.0
    assert relative_error(abs(steepest), float(printed_rate_hz_per_s)) < 0.01


@pytest.mark.parametrize(
    ("altitude_km", "instantaneous_hz_per_s"), [(600.0, 581.0), (1500.0, 182.0)]
)
def test_from_one_instant_to_the_next_the_shift_changes_faster_than_between_two_minutes(
    altitude_km: float, instantaneous_hz_per_s: float
) -> None:
    """Between two samples a minute apart the shift changes at the report's rate; from one
    instant to the next it changes faster, and fastest where it crosses zero, which for the pole
    is when the satellite passes over it. ADR-0015 records these rates — 581 Hz/s at 600 km and
    182 Hz/s at 1,500 km at 2 GHz — and work that depends on how fast the shift changes takes
    them."""
    altitude_m = altitude_km * 1000.0
    rise_deg = math.degrees(math.asin(EARTH_RADIUS_M / (EARTH_RADIUS_M + altitude_m)))
    over_the_pole_s = (90.0 - rise_deg) / 360.0 * orbital_period_s(altitude_m)

    before = shift_hz_of(
        circular_orbit_state(altitude_m, 90.0, 0.0, rise_deg, over_the_pole_s - 0.5)
    )
    after = shift_hz_of(
        circular_orbit_state(altitude_m, 90.0, 0.0, rise_deg, over_the_pole_s + 0.5)
    )

    rate_hz_per_s_of_the_instant = after - before
    assert rate_hz_per_s_of_the_instant == pytest.approx(-instantaneous_hz_per_s, abs=1.0)
    assert abs(rate_hz_per_s_of_the_instant) > float(TR_38_811_DOPPLER[altitude_km][1])


def test_the_doppler_shift_is_signed_by_whether_the_range_grows_or_shrinks() -> None:
    assert carrier_doppler_shift_hz(-1000.0, S_BAND_HZ) == pytest.approx(
        1000.0 * S_BAND_HZ / SPEED_OF_LIGHT_MPS
    )
    assert carrier_doppler_shift_hz(1000.0, S_BAND_HZ) == pytest.approx(
        -1000.0 * S_BAND_HZ / SPEED_OF_LIGHT_MPS
    )
    assert carrier_doppler_shift_hz(0.0, S_BAND_HZ) == 0.0
    # Twice the carrier gives twice the shift: it is a shift of the carrier itself.
    assert carrier_doppler_shift_hz(-7.0, 2.0 * S_BAND_HZ) == pytest.approx(
        2.0 * carrier_doppler_shift_hz(-7.0, S_BAND_HZ)
    )


def test_across_a_pass_the_shift_falls_from_positive_at_the_rise_to_negative_at_the_setting() -> (
    None
):
    shifts = [shift_hz_of(state) for state in pass_sampled_every_minute(600.0)]

    assert shifts[0] > 0.0 > shifts[-1]
    assert shifts == sorted(shifts, reverse=True)


# ---------------------------------------------------------------------------
# What a circular orbit is
# ---------------------------------------------------------------------------


def test_a_satellite_keeps_the_height_of_its_orbit_and_the_speed_of_a_circular_orbit() -> None:
    altitude_m = 550_000.0
    for sim_time_s in (0.0, 1.0, 1234.5, 6000.0):
        state = circular_orbit_state(altitude_m, 53.0, 30.0, 7.5, sim_time_s)

        assert float(np.linalg.norm(state.position_m)) == pytest.approx(
            EARTH_RADIUS_M + altitude_m, rel=1e-9
        )
    # 7,589 m/s and 95.5 minutes at 550 km: the figures of a low orbit.
    assert orbital_speed_mps(altitude_m) == pytest.approx(7589.0, abs=0.1)
    assert orbital_period_s(altitude_m) / 60.0 == pytest.approx(95.5, abs=0.02)
    assert orbital_speed_mps(0.0) == pytest.approx(7909.8, abs=0.1)


def test_the_velocity_carries_the_satellite_from_where_it_is_to_where_it_is_a_moment_later() -> (
    None
):
    """Position and velocity are two readings of one motion: what the velocity says the satellite
    does in a millisecond is what the position says it did."""
    for sim_time_s in (0.0, 317.0, 5000.0):
        now = circular_orbit_state(1_200_000.0, 97.6, 200.0, 111.0, sim_time_s)
        soon = circular_orbit_state(1_200_000.0, 97.6, 200.0, 111.0, sim_time_s + 1e-3)

        assert soon.position_m - now.position_m == pytest.approx(now.velocity_mps * 1e-3, abs=1e-4)


def test_a_satellite_is_where_it_was_whenever_its_place_is_asked_for() -> None:
    """Nothing is carried from one sample to the next: the place at 3,000 s is the same whether
    it is the first sample asked for or the three-thousandth."""
    asked_first = circular_orbit_state(600_000.0, 53.0, 10.0, 20.0, 3000.0)
    for step in range(60):
        circular_orbit_state(600_000.0, 53.0, 10.0, 20.0, step * 50.0)
    asked_last = circular_orbit_state(600_000.0, 53.0, 10.0, 20.0, 3000.0)

    assert asked_last.position_m.tobytes() == asked_first.position_m.tobytes()
    assert asked_last.velocity_mps.tobytes() == asked_first.velocity_mps.tobytes()


def test_a_period_later_the_satellite_is_back_where_it_was_and_the_earth_has_turned_under_it() -> (
    None
):
    altitude_m = 550_000.0
    now = circular_orbit_state(altitude_m, 53.0, 30.0, 7.5, 0.0)
    later = circular_orbit_state(altitude_m, 53.0, 30.0, 7.5, orbital_period_s(altitude_m))

    # The orbit has closed in the frame that does not turn; in the frame fixed to the Earth the
    # place it returned to has been carried west by the angle the Earth turned in one period.
    assert inertial_to_earth_fixed(now.position_m, orbital_period_s(altitude_m)) == pytest.approx(
        later.position_m
    )
    assert earth_rotation_angle_rad(orbital_period_s(altitude_m)) == pytest.approx(
        2.0 * math.pi * orbital_period_s(altitude_m) / EARTH_SIDEREAL_DAY_S
    )


def test_the_earth_turns_once_a_sidereal_day() -> None:
    assert earth_rotation_angle_rad(0.0) == 0.0
    assert earth_rotation_angle_rad(EARTH_SIDEREAL_DAY_S) == pytest.approx(2.0 * math.pi)

    # A direction fixed in the sky drifts west as the Earth turns east.
    quarter_day = inertial_to_earth_fixed(np.array((1.0, 0.0, 0.0)), EARTH_SIDEREAL_DAY_S / 4.0)
    assert quarter_day == pytest.approx((0.0, -1.0, 0.0))

    # A place fixed to the Earth stays where it is in the frame fixed to the Earth.
    greenwich = ground_position_m(0.0, 0.0)
    assert inertial_to_earth_fixed(earth_fixed_to_inertial(greenwich, 1234.0), 1234.0) == (
        pytest.approx(greenwich)
    )


# ---------------------------------------------------------------------------
# The phase of every satellite at the start
# ---------------------------------------------------------------------------


def test_the_planes_and_the_phases_of_a_shell_follow_from_its_own_numbers() -> None:
    aligned = shell()
    turned = shell(phasing_factor_f=11)

    # The planes are a full turn apart in right ascension, as many as there are.
    assert plane_raan_deg(aligned, 0) == 0.0
    assert plane_raan_deg(aligned, 36) == pytest.approx(180.0)
    assert plane_raan_deg(aligned, 71) == pytest.approx(355.0)
    # Within a plane the satellites are a full turn apart, as many as there are.
    assert initial_phase_deg(aligned, 0, 0) == 0.0
    assert initial_phase_deg(aligned, 0, 11) == pytest.approx(180.0)
    assert initial_phase_deg(aligned, 0, 21) == pytest.approx(21 * 360.0 / 22.0)
    # With no phasing every plane starts alike; with a phasing factor each plane is turned by that
    # many steps of the whole shell's pattern from the one before it.
    assert initial_phase_deg(aligned, 1, 0) == initial_phase_deg(aligned, 0, 0)
    assert initial_phase_deg(turned, 1, 0) == pytest.approx(360.0 / (72 * 22) * 11.0)
    assert initial_phase_deg(turned, 3, 0) == pytest.approx(3 * 360.0 / (72 * 22) * 11.0)
    # The two offsets move the first plane and the first satellite, and nothing else.
    shifted = shell(raan_offset_deg=30.0, phase_offset_deg=7.5)
    assert plane_raan_deg(shifted, 0) == 30.0
    assert initial_phase_deg(shifted, 0, 0) == 7.5
    assert initial_phase_deg(shifted, 0, 1) == pytest.approx(7.5 + 360.0 / 22.0)


def test_a_satellite_of_a_shell_is_asked_for_by_a_plane_and_a_place_that_exist() -> None:
    orbit = shell()

    with pytest.raises(IndexError):
        initial_phase_deg(orbit, 72, 0)
    with pytest.raises(IndexError):
        initial_phase_deg(orbit, 0, 22)
    with pytest.raises(IndexError):
        plane_raan_deg(orbit, -1)
    with pytest.raises(IndexError):
        satellite_state(orbit, 72, 0, 0.0)
    assert satellite_state(orbit, 71, 21, 0.0).position_m.shape == (3,)


def test_every_satellite_of_a_shell_has_a_place_of_its_own_at_the_start() -> None:
    for orbit in (
        shell(),
        shell(phasing_factor_f=11),
        shell(plane_count=6, satellites_per_plane=58),
    ):
        places = {
            tuple(satellite_state(orbit, plane, index, 0.0).position_m)
            for plane in range(orbit.plane_count)
            for index in range(orbit.satellites_per_plane)
        }

        assert len(places) == orbit.satellite_count


def test_a_satellite_over_the_parks_meridian_is_straight_up_from_the_equator_beneath_it() -> None:
    orbit = shell(
        altitude_km=35786.0,
        inclination_deg=0.0,
        plane_count=1,
        satellites_per_plane=1,
        phase_offset_deg=120.0,
    )

    state = satellite_state(orbit, 0, 0, 0.0)

    longitude_deg = math.degrees(math.atan2(state.position_m[1], state.position_m[0]))
    assert longitude_deg == pytest.approx(120.0)
    assert to_local_frame(state.position_m, 0.0, 120.0) == pytest.approx(
        (0.0, 0.0, 35786e3), rel=1e-9, abs=1e-3
    )


# ---------------------------------------------------------------------------
# The frame of a place, what it sees, and whether the Earth is in the way
# ---------------------------------------------------------------------------


def test_the_frame_of_a_place_has_east_north_and_up_where_the_engine_expects_them() -> None:
    """The engine reads ``position_m`` with ``z`` up; the frame of a place is the venue's own, so
    a satellite's place in it is what an antenna of the engine is pointed at."""
    place = ground_position_m(*PARK)
    east, north, up = local_axes(*PARK)

    # Up leaves the Earth's surface at the place; east and north lie along it, at right angles.
    assert up == pytest.approx(place / EARTH_RADIUS_M)
    assert float(up @ east) == pytest.approx(0.0, abs=1e-12)
    assert float(up @ north) == pytest.approx(0.0, abs=1e-12)
    assert float(east @ north) == pytest.approx(0.0, abs=1e-12)
    # East is the direction in which longitude grows, and north the one in which latitude does.
    just_east = ground_position_m(PARK[0], PARK[1] + 0.001)
    assert float((just_east - place) @ east) > 0.0
    # A step along a parallel of latitude curves by less than a millimetre towards the pole.
    assert float((just_east - place) @ north) == pytest.approx(0.0, abs=1e-3)
    just_north = ground_position_m(PARK[0] + 0.001, PARK[1])
    assert float((just_north - place) @ north) > 0.0
    assert float((just_north - place) @ east) == pytest.approx(0.0, abs=1e-9)


def test_a_place_sees_a_satellite_overhead_at_the_zenith_and_one_beside_it_on_the_horizon() -> None:
    place = ground_position_m(*PARK)
    east, north, up = local_axes(*PARK)

    # A satellite over the place is straight up, at the height of its orbit.
    over = SatelliteState(place + 600e3 * up, np.zeros(3))
    assert to_local_frame(over.position_m, *PARK) == pytest.approx((0.0, 0.0, 600e3), abs=1e-6)
    zenith = link_geometry(over, *PARK)
    assert zenith.position_m == pytest.approx((0.0, 0.0, 600e3), abs=1e-6)
    assert zenith.elevation_deg == pytest.approx(90.0)
    assert zenith.slant_range_m == pytest.approx(600e3)
    assert zenith.range_rate_mps == pytest.approx(0.0)
    assert zenith.one_way_delay_s == pytest.approx(600e3 / SPEED_OF_LIGHT_MPS)

    # One to the east lies on the horizon, at an azimuth of 90°; one to the north at 0°.
    eastward = SatelliteState(place + 1_000_000.0 * east, np.zeros(3))
    assert to_local_frame(eastward.position_m, *PARK)[:2] == pytest.approx(
        (1_000_000.0, 0.0), abs=1e-6
    )
    assert elevation_deg(eastward.position_m, *PARK) == pytest.approx(0.0, abs=1e-6)
    assert link_geometry(eastward, *PARK).azimuth_deg == pytest.approx(90.0, abs=1e-6)
    northward = SatelliteState(place + 1_000_000.0 * north, np.zeros(3))
    assert link_geometry(northward, *PARK).azimuth_deg == pytest.approx(0.0, abs=1e-6)
    assert slant_range_m(northward.position_m, *PARK) == pytest.approx(1_000_000.0)


def test_the_azimuth_a_place_reports_is_the_engines_turned_by_ninety_degrees() -> None:
    """The engine points an antenna by an azimuth counted from ``+x`` towards ``+y``. In the frame
    of a place, where ``x`` is east and ``y`` is north, that is 90° less than the azimuth a place
    reports, which is counted clockwise from north: the vector the engine points at that angle is
    the one from the place to the satellite."""
    place = ground_position_m(*PARK)
    east, north, up = local_axes(*PARK)
    seen_at_deg, towards_the_deg = 30.0, 40.0
    horizontal = math.cos(math.radians(seen_at_deg))
    towards = (
        horizontal * math.cos(math.radians(towards_the_deg)) * north
        + horizontal * math.sin(math.radians(towards_the_deg)) * east
        + math.sin(math.radians(seen_at_deg)) * up
    )
    satellite = SatelliteState(place + 1_000_000.0 * towards, np.zeros(3))

    seen = link_geometry(satellite, *PARK)

    assert seen.azimuth_deg == pytest.approx(towards_the_deg, abs=1e-6)
    assert seen.elevation_deg == pytest.approx(seen_at_deg, abs=1e-6)
    pointed = boresight_vector((90.0 - seen.azimuth_deg) % 360.0, seen.elevation_deg)
    assert pointed == pytest.approx(seen.position_m / np.linalg.norm(seen.position_m))


def test_the_earth_hides_a_satellite_that_is_on_its_far_side() -> None:
    place = ground_position_m(*PARK)
    far_side = -place * ((EARTH_RADIUS_M + 600e3) / EARTH_RADIUS_M)

    assert elevation_deg(far_side, *PARK) < 0.0
    assert not line_of_sight_is_clear(place, far_side)
    assert not is_visible(SatelliteState(far_side, np.zeros(3)), *PARK, min_elevation_deg=0.0)


def test_a_satellite_is_visible_at_the_mask_and_not_below_it() -> None:
    at_ten_degrees = SatelliteState(satellite_at_elevation(600e3, 10.0, PARK), np.zeros(3))
    just_below = SatelliteState(satellite_at_elevation(600e3, 9.0, PARK), np.zeros(3))

    assert elevation_deg(at_ten_degrees.position_m, *PARK) == pytest.approx(10.0)
    assert is_visible(at_ten_degrees, *PARK, min_elevation_deg=10.0)
    assert not is_visible(just_below, *PARK, min_elevation_deg=10.0)
    assert is_visible(just_below, *PARK, min_elevation_deg=5.0)


def test_a_terminal_in_motion_adds_its_own_speed_to_the_rate_at_which_the_range_changes() -> None:
    place = ground_position_m(*PARK)
    _, _, up = local_axes(*PARK)
    falling = SatelliteState(place + 600e3 * up, -1000.0 * up)

    still = link_geometry(falling, *PARK)
    running_away = link_geometry(falling, *PARK, terminal_velocity_mps=-(1000.0 / 3.6) * up)

    assert still.range_rate_mps == pytest.approx(-1000.0)
    assert running_away.range_rate_mps == pytest.approx(-1000.0 + 1000.0 / 3.6)


# ---------------------------------------------------------------------------
# The module keeps to mathematics
# ---------------------------------------------------------------------------


def test_nothing_in_the_module_reads_a_clock_or_drew_a_random_number() -> None:
    source = inspect.getsource(orbits)

    for forbidden in ("time.time", "datetime.now", "perf_counter", "random.", "np.random"):
        assert forbidden not in source
