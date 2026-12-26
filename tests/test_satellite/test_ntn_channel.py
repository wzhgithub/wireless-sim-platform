"""The channel between a satellite and the ground and the link budget, set against the figures 3GPP
prints, as ``wsim.engine_ref.ntn_channel`` gives them.

What passes the model is what the owner set as the pass (Q49, ADR-0015 "What counts as checked"):
for the S-band and Ka-band cases of TR 38.821 Table 6.1.1.1-9, the median of the coupling loss is
within 2 dB of the 50 percent column of TR 38.821 Table 6.1.1.2-1 (downlink). The uplink medians
are set beside Table 6.1.1.2-2 and reported; they are held to the same 2 dB here, which is more
than the pass asks. The 5 and 95 percent columns are set beside the model's and reported.

The figures of the tables the module implements are checked point by point where the reports
print them:

* TR 38.811 Table 6.6.1-1 (the probability of line of sight), Tables 6.6.2-1 to 6.6.2-3 (the
  shadowing and the clutter loss), Table 6.6.6.2.1-1 (the tropospheric scintillation at 20 GHz)
  and clause 6.6.6.1.4 (the ionospheric scintillation of the S band, 2.2 dB);
* TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2 (the two sets of satellite parameters), Table 6.1.1.1-3
  (the terminals), Table 6.1.1.1-6 (the beam spacing), Table 6.1.3.2-1 (the set-up of the link
  budget) and Table 6.1.3.3-1 (the link budgets);
* the Bessel function of the antenna pattern against its tabulated values.

Every function is pure in its arguments; the one that draws takes a ``DeterministicRng`` of the
platform and never a generator of its own, so the same seed gives the same distribution twice.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from presets_examples.constellations import (
    BUILTIN_CONSTELLATION_BUILDERS,
    ConstellationBuilder,
    build_geo_constellation,
    build_leo_1200_constellation,
    build_meo_10000_constellation,
    build_starlink_gen1_constellation,
    service_link_parameters,
)
from wsim.contracts.constellation import FrequencyBand
from wsim.engine_ref import ntn_channel
from wsim.engine_ref.ntn_channel import (
    BAND_FREQUENCIES,
    Environment,
    Provenance,
    SatelliteParameterSet,
    TerminalKind,
    adjacent_beam_spacing,
    aperture_max_gain_db,
    atmospheric_gas_attenuation_db,
    basic_path_loss_db,
    beam_boresights,
    bessel_j1,
    calibration_cases,
    calibration_link_budget,
    circular_aperture_pattern_db,
    coupling_loss_samples,
    coupling_loss_statistics,
    draw_shadow_fading_db,
    draw_terminal_in_cell,
    g_over_t_db_per_k,
    half_power_beamwidth_deg,
    ionospheric_scintillation_db,
    large_scale_parameters,
    link_budget,
    payload_parameters,
    rain_coefficients,
    rain_specific_attenuation_db_per_km,
    ray_from_satellite,
    terminal_parameters,
    tropospheric_scintillation_db,
    zenith_gas_attenuation_db,
)
from wsim.engine_ref.orbits import EARTH_RADIUS_M, slant_range_m_at_elevation
from wsim.engine_ref.orbits import elevation_deg as elevation_seen_from
from wsim.store.rng import SeededRng

S_BAND_HZ = 2e9
KA_DOWNLINK_HZ = 20e9
KA_UPLINK_HZ = 30e9

# ---------------------------------------------------------------------------
# The Bessel function of the antenna pattern (TR 38.811 clause 6.4.1)
# ---------------------------------------------------------------------------

#: J1 at a few points, from its defining series ``Σ (−1)^k (x/2)^(2k+1) / (k! (k+1)!)`` summed
#: in exact arithmetic — the values the tables of mathematical functions print.
BESSEL_J1_TABLE = (
    (0.5, 0.2422684576748739),
    (1.0, 0.4400505857449335),
    (2.0, 0.5767248077568734),
    (3.0, 0.3390589585259365),
    (5.0, -0.3275791375914652),
    (10.0, 0.04347274616886114),
    (20.0, 0.06683312417585005),
)


@pytest.mark.parametrize(("x", "printed"), BESSEL_J1_TABLE)
def test_bessel_j1_matches_the_tabulated_values(x: float, printed: float) -> None:
    assert bessel_j1(x) == pytest.approx(printed, rel=1e-6, abs=1e-12)


def test_the_pattern_is_normalised_and_falls_to_half_power_at_the_printed_width() -> None:
    """TR 38.811 clause 6.4.1: G = 4·|J1(ka sin θ)/(ka sin θ)|², which is 1 on the axis, one half
    where ka·sin θ = 1.6163, zero at the first null of J1 and −17.6 dB at its first side lobe."""
    assert circular_aperture_pattern_db(0.0) == pytest.approx(0.0, abs=1e-9)
    assert circular_aperture_pattern_db(ntn_channel.X_AT_HALF_POWER) == pytest.approx(
        -3.0103, abs=1e-3
    )
    assert circular_aperture_pattern_db(3.831705970207512) < -150.0
    # The first side lobe, between the first and the second null of J1, peaks at −17.6 dB.
    side_lobe = circular_aperture_pattern_db(np.linspace(3.84, 7.0, 4000))
    assert side_lobe.max() == pytest.approx(-17.6, abs=0.1)


#: TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2: aperture and band, and the 3 dB beamwidth printed.
PRINTED_BEAMWIDTHS = (
    pytest.param(22.0, S_BAND_HZ, 0.4011, id="GEO S band, 22 m"),
    pytest.param(5.0, KA_DOWNLINK_HZ, 0.1765, id="GEO Ka band, 5 m"),
    pytest.param(2.0, S_BAND_HZ, 4.4127, id="LEO S band, 2 m"),
    pytest.param(0.5, KA_DOWNLINK_HZ, 1.7647, id="LEO Ka band, 0.5 m"),
    pytest.param(12.0, S_BAND_HZ, 0.7353, id="Set 2, GEO S band, 12 m"),
    pytest.param(2.0, KA_DOWNLINK_HZ, 0.4412, id="Set 2, GEO Ka band, 2 m"),
    pytest.param(1.0, S_BAND_HZ, 8.8320, id="Set 2, LEO S band, 1 m"),
    pytest.param(0.2, KA_DOWNLINK_HZ, 4.4127, id="Set 2, LEO Ka band, 0.2 m"),
)


@pytest.mark.parametrize(("diameter_m", "frequency_hz", "printed_deg"), PRINTED_BEAMWIDTHS)
def test_the_half_power_beamwidth_of_an_aperture_is_3gpps(
    diameter_m: float, frequency_hz: float, printed_deg: float
) -> None:
    """The pattern of clause 6.4.1 read at its half-power points gives the beamwidths of the two
    sets; the report prints them to four digits."""
    assert half_power_beamwidth_deg(diameter_m, frequency_hz) == pytest.approx(
        printed_deg, rel=5e-3
    )


#: TR 38.821 Table 6.1.1.1-6: the adjacent beam spacing on the UV plane, ABS = √3·sin(HPBW/2).
PRINTED_BEAM_SPACING = (
    pytest.param(0.4011, 0.0061, id="Set 1, S band, GEO"),
    pytest.param(0.1765, 0.0027, id="Set 1, Ka band, GEO"),
    pytest.param(0.7353, 0.0111, id="Set 2, S band, GEO"),
    pytest.param(0.4412, 0.0067, id="Set 2, Ka band, GEO"),
    pytest.param(4.4127, 0.0668, id="Set 1, S band, LEO"),
    pytest.param(1.7647, 0.0267, id="Set 1, Ka band, LEO"),
    pytest.param(8.8320, 0.1334, id="Set 2, S band, LEO"),
    pytest.param(4.4127, 0.0667, id="Set 2, Ka band, LEO"),
)


@pytest.mark.parametrize(("hpbw_deg", "printed"), PRINTED_BEAM_SPACING)
def test_the_adjacent_beam_spacing_is_3gpps(hpbw_deg: float, printed: float) -> None:
    assert adjacent_beam_spacing(hpbw_deg) == pytest.approx(printed, rel=2e-2)


#: TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2, Note 2: the beam diameter at nadir, informative.
PRINTED_BEAM_DIAMETERS_KM = (
    ("set_1", "GEO", "S", 35786.0, 250.0),
    ("set_1", "GEO", "Ka", 35786.0, 110.0),
    ("set_1", "LEO-1200", "S", 1200.0, 90.0),
    ("set_1", "LEO-1200", "Ka", 1200.0, 40.0),
    ("set_1", "LEO-600", "S", 600.0, 50.0),
    ("set_1", "LEO-600", "Ka", 600.0, 20.0),
    ("set_2", "GEO", "S", 35786.0, 450.0),
    ("set_2", "GEO", "Ka", 35786.0, 280.0),
    ("set_2", "LEO-1200", "S", 1200.0, 190.0),
    ("set_2", "LEO-1200", "Ka", 1200.0, 90.0),
    ("set_2", "LEO-600", "S", 600.0, 90.0),
    ("set_2", "LEO-600", "Ka", 600.0, 50.0),
)


@pytest.mark.parametrize(
    ("parameter_set", "orbit", "band", "altitude_km", "printed_km"), PRINTED_BEAM_DIAMETERS_KM
)
def test_the_beam_diameter_at_nadir_is_3gpps_informative_value(
    parameter_set: str, orbit: str, band: FrequencyBand, altitude_km: float, printed_km: float
) -> None:
    payload = payload_parameters(SatelliteParameterSet(parameter_set), orbit, band)
    diameter_km = payload.beam_diameter_km(altitude_km)
    assert diameter_km == pytest.approx(printed_km, rel=0.1)


def test_the_two_sets_hold_the_figures_tr_38_821_prints() -> None:
    """Table 6.1.1.1-1, GEO, Ka band: a 5 m aperture for the downlink and 3.33 m for the uplink,
    40 dBW/MHz, 58.5 dBi at both ends and 28 dB/K. Table 6.1.1.1-2, LEO-600, S band: 1 m, 28
    dBW/MHz, 24 dBi and −4.9 dB/K."""
    geo_ka = payload_parameters(SatelliteParameterSet.SET_1, "GEO", "Ka")
    assert geo_ka.downlink_aperture_m == 5.0
    assert geo_ka.uplink_aperture_m == 3.33
    assert geo_ka.eirp_density_dbw_per_mhz == 40.0
    assert geo_ka.tx_max_gain_db == 58.5
    assert geo_ka.rx_max_gain_db == 58.5
    assert geo_ka.g_over_t_db_per_k == 28.0
    leo_s = payload_parameters(SatelliteParameterSet.SET_2, "LEO-600", "S")
    assert leo_s.downlink_aperture_m == 1.0
    assert leo_s.eirp_density_dbw_per_mhz == 28.0
    assert leo_s.tx_max_gain_db == 24.0
    assert leo_s.rx_max_gain_db == 24.0
    assert leo_s.g_over_t_db_per_k == -4.9
    with pytest.raises(KeyError):
        payload_parameters(SatelliteParameterSet.SET_1, "LEO-1500", "S")


def test_the_terminals_have_the_gain_and_g_over_t_of_table_6_1_1_1_3() -> None:
    """The VSAT of 60 cm: 43.2 dBi at 30 GHz and G/T = 15.9 dB/K at 20 GHz with an antenna at
    150 K and a noise figure of 1.2 dB. The handheld: 0 dBi, and G/T = −31.6 dB/K with 290 K and
    7 dB. Both G/T are the figures of TR 38.821 Table 6.1.3.3-1."""
    vsat = terminal_parameters(TerminalKind.VSAT)
    handheld = terminal_parameters(TerminalKind.HANDHELD)
    assert vsat.tx_gain_db(KA_UPLINK_HZ) == pytest.approx(43.2, abs=0.15)
    assert vsat.g_over_t_db_per_k(KA_DOWNLINK_HZ) == pytest.approx(15.9, abs=0.1)
    assert handheld.g_over_t_db_per_k(S_BAND_HZ) == pytest.approx(-31.6, abs=0.1)
    assert handheld.tx_gain_db(S_BAND_HZ) == 0.0
    assert aperture_max_gain_db(0.6, KA_DOWNLINK_HZ) == pytest.approx(39.8, abs=0.1)


def test_g_over_t_adds_the_noise_figure_to_the_antenna_temperature() -> None:
    """TR 38.821 clause 6.1.3.1, equation 6.1.3.1-3: G/T = G_R − 10·log10(T_ant + (F − 1)·T_0)."""
    assert g_over_t_db_per_k(39.8, 1.2, 150.0) == pytest.approx(15.9, abs=0.1)
    assert g_over_t_db_per_k(0.0, 0.0, 290.0) == pytest.approx(-24.62, abs=0.01)


# ---------------------------------------------------------------------------
# TR 38.811 Table 6.6.1-1: the probability of line of sight
# ---------------------------------------------------------------------------

ELEVATIONS = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0)

#: TR 38.811 Table 6.6.1-1, in percent: dense urban, urban, suburban and rural.
LOS_PROBABILITY_PERCENT = {
    "dense_urban": (28.2, 33.1, 39.8, 46.8, 53.7, 61.2, 73.8, 82.0, 98.1),
    "urban": (24.6, 38.6, 49.3, 61.3, 72.6, 80.5, 91.9, 96.8, 99.2),
    "suburban": (78.2, 86.9, 91.9, 92.9, 93.5, 94.0, 94.9, 95.2, 99.8),
    "rural": (78.2, 86.9, 91.9, 92.9, 93.5, 94.0, 94.9, 95.2, 99.8),
}


@pytest.mark.parametrize("environment", sorted(LOS_PROBABILITY_PERCENT))
def test_the_probability_of_line_of_sight_is_3gpps_at_each_elevation(environment: str) -> None:
    printed = LOS_PROBABILITY_PERCENT[environment]
    for elevation_deg, percent in zip(ELEVATIONS, printed, strict=True):
        parameters = large_scale_parameters(
            Environment(environment), S_BAND_HZ, band="S", los=True, elevation_deg=elevation_deg
        )
        assert parameters.los_probability == pytest.approx(percent / 100.0, abs=1e-9)


def test_the_probability_of_line_of_sight_takes_the_nearest_reference_elevation() -> None:
    """TR 38.811 clause 6.6.1: the probability is taken from the nearest reference elevation."""
    at_10 = large_scale_parameters(
        Environment.DENSE_URBAN, S_BAND_HZ, band="S", los=True, elevation_deg=10.0
    ).los_probability
    at_20 = large_scale_parameters(
        Environment.DENSE_URBAN, S_BAND_HZ, band="S", los=True, elevation_deg=20.0
    ).los_probability
    just_below_15 = large_scale_parameters(
        Environment.DENSE_URBAN, S_BAND_HZ, band="S", los=True, elevation_deg=14.9
    ).los_probability
    just_above_15 = large_scale_parameters(
        Environment.DENSE_URBAN, S_BAND_HZ, band="S", los=True, elevation_deg=15.1
    ).los_probability
    assert just_below_15 == at_10
    assert just_above_15 == at_20
    assert at_10 < at_20


# ---------------------------------------------------------------------------
# TR 38.811 Tables 6.6.2-1 to 6.6.2-3: shadow fading and clutter loss
# ---------------------------------------------------------------------------

#: TR 38.811 Tables 6.6.2-1 to 6.6.2-3, per environment and band: at each elevation the deviation
#: of the shadowing in line of sight, the clutter loss out of line of sight, and the deviation of
#: the shadowing out of line of sight. Suburban and rural share Table 6.6.2-3.
SHADOWING_TABLES = {
    "dense_urban": {
        "S": (
            (3.5, 15.5, 34.3),
            (3.4, 13.9, 30.9),
            (2.9, 12.4, 29.0),
            (3.0, 11.7, 27.7),
            (3.1, 10.6, 26.8),
            (2.7, 10.5, 26.2),
            (2.5, 10.1, 25.8),
            (2.3, 9.2, 25.5),
            (1.2, 9.2, 25.5),
        ),
        "Ka": (
            (2.9, 17.1, 44.3),
            (2.4, 17.1, 39.9),
            (2.7, 15.6, 37.5),
            (2.4, 14.6, 35.8),
            (2.4, 14.2, 34.6),
            (2.7, 12.6, 33.8),
            (2.6, 12.1, 33.3),
            (2.8, 12.3, 33.0),
            (0.6, 12.3, 32.9),
        ),
    },
    "urban": {
        "S": (
            (4.0, 6.0, 34.3),
            (4.0, 6.0, 30.9),
            (4.0, 6.0, 29.0),
            (4.0, 6.0, 27.7),
            (4.0, 6.0, 26.8),
            (4.0, 6.0, 26.2),
            (4.0, 6.0, 25.8),
            (4.0, 6.0, 25.5),
            (4.0, 6.0, 25.5),
        ),
        "Ka": (
            (4.0, 6.0, 44.3),
            (4.0, 6.0, 39.9),
            (4.0, 6.0, 37.5),
            (4.0, 6.0, 35.8),
            (4.0, 6.0, 34.6),
            (4.0, 6.0, 33.8),
            (4.0, 6.0, 33.3),
            (4.0, 6.0, 33.0),
            (4.0, 6.0, 32.9),
        ),
    },
    "suburban": {
        "S": (
            (1.79, 8.93, 19.52),
            (1.14, 9.08, 18.17),
            (1.14, 8.78, 18.42),
            (0.92, 10.25, 18.28),
            (1.42, 10.56, 18.63),
            (1.56, 10.74, 17.68),
            (0.85, 10.17, 16.50),
            (0.72, 11.52, 16.30),
            (0.72, 11.52, 16.30),
        ),
        "Ka": (
            (1.9, 10.7, 29.5),
            (1.6, 10.0, 24.6),
            (1.9, 11.2, 21.9),
            (2.3, 11.6, 20.0),
            (2.7, 11.8, 18.7),
            (3.1, 10.8, 17.8),
            (3.0, 10.8, 17.2),
            (3.6, 10.8, 16.9),
            (0.4, 10.8, 16.8),
        ),
    },
    "rural": {},  # the table of the suburban scenario, Table 6.6.2-3, filled below
}
SHADOWING_TABLES["rural"] = SHADOWING_TABLES["suburban"]

BAND_HZ = {"S": S_BAND_HZ, "Ka": KA_DOWNLINK_HZ}


@pytest.mark.parametrize("environment", sorted(SHADOWING_TABLES))
@pytest.mark.parametrize("band", ("S", "Ka"))
def test_the_shadowing_and_the_clutter_loss_are_3gpps_at_each_elevation(
    environment: str, band: FrequencyBand
) -> None:
    printed = SHADOWING_TABLES[environment][band]
    for elevation_deg, (sigma_los, clutter_nlos, sigma_nlos) in zip(
        ELEVATIONS, printed, strict=True
    ):
        in_los = large_scale_parameters(
            Environment(environment),
            BAND_HZ[band],
            band=band,
            los=True,
            elevation_deg=elevation_deg,
        )
        out_of_los = large_scale_parameters(
            Environment(environment),
            BAND_HZ[band],
            band=band,
            los=False,
            elevation_deg=elevation_deg,
        )
        assert in_los.shadow_fading_std_db == pytest.approx(sigma_los, abs=1e-9)
        assert in_los.clutter_loss_db == 0.0
        assert out_of_los.shadow_fading_std_db == pytest.approx(sigma_nlos, abs=1e-9)
        assert out_of_los.clutter_loss_db == pytest.approx(clutter_nlos, abs=1e-9)


def test_a_line_of_sight_link_carries_no_clutter_loss() -> None:
    """TR 38.811 clause 6.6.2: in line of sight the clutter loss is negligible, 0 dB."""
    parameters = large_scale_parameters(
        Environment.DENSE_URBAN, KA_DOWNLINK_HZ, band="Ka", los=True, elevation_deg=10.0
    )
    assert parameters.clutter_loss_db == 0.0


def test_ku_band_is_interpolated_between_s_and_ka_and_l_band_is_extrapolated() -> None:
    """The tables give S band and Ka band only. A figure in Ku band lies between the two, in
    proportion to the logarithm of the frequency, and says that it is interpolated; one in L band
    lies beyond the S-band figure, away from Ka, and says that it is extrapolated."""
    ku_downlink = BAND_FREQUENCIES["Ku"].downlink_hz
    l_band = BAND_FREQUENCIES["L"].downlink_hz
    at_s = large_scale_parameters(
        Environment.DENSE_URBAN, S_BAND_HZ, band="S", los=False, elevation_deg=10.0
    )
    at_ka = large_scale_parameters(
        Environment.DENSE_URBAN, KA_DOWNLINK_HZ, band="Ka", los=False, elevation_deg=10.0
    )
    at_ku = large_scale_parameters(
        Environment.DENSE_URBAN, ku_downlink, band="Ku", los=False, elevation_deg=10.0
    )
    at_l = large_scale_parameters(
        Environment.DENSE_URBAN, l_band, band="L", los=False, elevation_deg=10.0
    )
    assert at_s.provenance == Provenance.TABULATED
    assert at_ka.provenance == Provenance.TABULATED
    assert at_ku.provenance == Provenance.INTERPOLATED
    assert at_l.provenance == Provenance.EXTRAPOLATED
    assert min(at_s.clutter_loss_db, at_ka.clutter_loss_db) < at_ku.clutter_loss_db
    assert at_ku.clutter_loss_db < max(at_s.clutter_loss_db, at_ka.clutter_loss_db)
    share = math.log(ku_downlink / S_BAND_HZ) / math.log(KA_DOWNLINK_HZ / S_BAND_HZ)
    assert at_ku.clutter_loss_db == pytest.approx(15.5 + share * (17.1 - 15.5), abs=1e-9)
    # Below S band the extrapolation runs on from S band, away from the Ka-band figure.
    beyond = math.log(l_band / S_BAND_HZ) / math.log(KA_DOWNLINK_HZ / S_BAND_HZ)
    assert at_l.clutter_loss_db == pytest.approx(15.5 + beyond * (17.1 - 15.5), abs=1e-9)
    assert at_l.clutter_loss_db < 15.5
    assert "interpolated" in at_ku.source
    assert "extrapolated" in at_l.source


@pytest.mark.parametrize("environment", ("suburban", "rural"))
def test_the_shadowing_in_l_band_is_never_negative(environment: str) -> None:
    """The line from S band to Ka band, run on below S band, crosses zero: in the suburban and the
    rural scenario, in line of sight at 80°, it gives 0.72 dB at 2 GHz and would give −0.15 dB at
    1 GHz. A deviation is not negative. Where the line falls below zero the figure is held at 0 dB,
    the source says so, and a draw can be taken from it; above the crossing the line stands, 0.36 dB
    at 1.5 GHz. A figure the line keeps positive, as the clutter loss, is not held."""
    at_1_ghz = large_scale_parameters(
        Environment(environment), 1e9, band="L", los=True, elevation_deg=80.0
    )
    assert at_1_ghz.provenance is Provenance.EXTRAPOLATED
    assert at_1_ghz.shadow_fading_std_db == 0.0
    assert "held at 0 dB" in at_1_ghz.source
    assert draw_shadow_fading_db(SeededRng(1, "l-band"), at_1_ghz.shadow_fading_std_db) == 0.0
    at_1_5_ghz = large_scale_parameters(
        Environment(environment), 1.5e9, band="L", los=True, elevation_deg=80.0
    )
    assert at_1_5_ghz.shadow_fading_std_db == pytest.approx(0.36, abs=0.01)
    assert "held at 0 dB" not in at_1_5_ghz.source
    out_of_los = large_scale_parameters(
        Environment(environment), 1e9, band="L", los=False, elevation_deg=80.0
    )
    assert out_of_los.clutter_loss_db > 11.5
    assert out_of_los.shadow_fading_std_db > 16.0
    assert "held at 0 dB" not in out_of_los.source


def test_the_basic_path_loss_is_the_free_space_loss_and_the_clutter_and_the_shadowing() -> None:
    """TR 38.811 clause 6.6.2, equation 6.6-4: PL_b = FSPL(d, f_c) + CL + SF."""
    assert basic_path_loss_db(1000.0, S_BAND_HZ, clutter_loss_db=6.0, shadow_fading_db=-2.5) == (
        pytest.approx(98.47 + 3.5, abs=0.02)
    )
    assert basic_path_loss_db(1000.0, S_BAND_HZ) == pytest.approx(98.47, abs=0.02)


def test_the_free_space_loss_follows_6_6_2() -> None:
    """FSPL(d, f_c) = 32.45 + 20·log10(f_c in GHz) + 20·log10(d in m): 98.47 dB at 1 km and 2 GHz,
    the same as Friis's expression."""
    assert ntn_channel.free_space_path_loss_db_38_811(1000.0, S_BAND_HZ) == pytest.approx(
        98.47, abs=0.01
    )
    assert ntn_channel.free_space_path_loss_db_38_811(37409.6e3, KA_DOWNLINK_HZ) == pytest.approx(
        209.93, abs=0.01
    )


# ---------------------------------------------------------------------------
# TR 38.811 clauses 6.6.4 to 6.6.6: the gases, the rain and the scintillation
# ---------------------------------------------------------------------------

#: TR 38.821 Table 6.1.3.3-1, the column "Atmospheric loss": the gas attenuation at the target
#: elevation of each orbit, as equation 6.6-8 of TR 38.811 gives it.
PRINTED_ATMOSPHERIC_LOSS = (
    pytest.param(KA_DOWNLINK_HZ, 12.5, 1.2, id="20 GHz at 12.5 degrees"),
    pytest.param(KA_UPLINK_HZ, 12.5, 1.1, id="30 GHz at 12.5 degrees"),
    pytest.param(S_BAND_HZ, 12.5, 0.2, id="2 GHz at 12.5 degrees"),
    pytest.param(KA_DOWNLINK_HZ, 20.0, 0.8, id="20 GHz at 20 degrees"),
    pytest.param(S_BAND_HZ, 20.0, 0.1, id="2 GHz at 20 degrees"),
    pytest.param(KA_DOWNLINK_HZ, 30.0, 0.5, id="20 GHz at 30 degrees"),
    pytest.param(KA_UPLINK_HZ, 30.0, 0.5, id="30 GHz at 30 degrees"),
    pytest.param(S_BAND_HZ, 30.0, 0.1, id="2 GHz at 30 degrees"),
)


@pytest.mark.parametrize(("frequency_hz", "elevation_deg", "printed_db"), PRINTED_ATMOSPHERIC_LOSS)
def test_the_gas_attenuation_is_the_figure_tr_38_821_prints(
    frequency_hz: float, elevation_deg: float, printed_db: float
) -> None:
    """TR 38.811 clause 6.6.4: A(α) = A_zenith(f)/sin α for the reference atmosphere of 288.15 K,
    1013.25 hPa and 7.5 g/m³. The report prints the loss to one decimal."""
    assert atmospheric_gas_attenuation_db(frequency_hz, elevation_deg) == pytest.approx(
        printed_db, abs=0.1
    )


def test_the_gas_attenuation_falls_as_the_elevation_rises() -> None:
    assert zenith_gas_attenuation_db(KA_DOWNLINK_HZ) == pytest.approx(0.26, abs=0.03)
    assert zenith_gas_attenuation_db(S_BAND_HZ) == pytest.approx(0.035, abs=0.01)
    low = atmospheric_gas_attenuation_db(KA_DOWNLINK_HZ, 10.0)
    high = atmospheric_gas_attenuation_db(KA_DOWNLINK_HZ, 90.0)
    assert low == pytest.approx(high / math.sin(math.radians(10.0)), rel=1e-9)
    with pytest.raises(ValueError):
        atmospheric_gas_attenuation_db(60e9, 30.0)


def test_ionospheric_scintillation_is_the_loss_of_clause_6_6_6_1_4() -> None:
    """A_IS = P_fluc/√2, with P_fluc scaled from 4 GHz by (f/4)^−1.5; at 2 GHz the report prints
    1.1 × 0.5^−1.5/√2 = 2.2 dB inside 20° of the magnetic equator, and 0 elsewhere and above
    6 GHz."""
    assert ionospheric_scintillation_db(S_BAND_HZ, latitude_deg=10.0) == pytest.approx(
        2.2, abs=0.05
    )
    assert ionospheric_scintillation_db(1.5e9, latitude_deg=-15.0) == pytest.approx(3.39, abs=0.02)
    assert ionospheric_scintillation_db(4e9, latitude_deg=0.0) == pytest.approx(
        1.1 / math.sqrt(2), abs=1e-9
    )
    assert ionospheric_scintillation_db(S_BAND_HZ, latitude_deg=30.0) == 0.0
    assert ionospheric_scintillation_db(S_BAND_HZ, latitude_deg=-70.0) == 0.0
    assert ionospheric_scintillation_db(KA_DOWNLINK_HZ, latitude_deg=0.0) == 0.0


#: TR 38.811 Table 6.6.6.2.1-1: the tropospheric attenuation exceeded 1 percent of the time at
#: 20 GHz, in Toulouse, by elevation.
TROPOSPHERIC_TABLE = (
    (10.0, 1.08),
    (20.0, 0.48),
    (30.0, 0.30),
    (40.0, 0.22),
    (50.0, 0.17),
    (60.0, 0.13),
    (70.0, 0.12),
    (80.0, 0.12),
    (90.0, 0.12),
)


@pytest.mark.parametrize(("elevation_deg", "printed_db"), TROPOSPHERIC_TABLE)
def test_the_tropospheric_scintillation_is_table_6_6_6_2_1_1_at_20_ghz(
    elevation_deg: float, printed_db: float
) -> None:
    assert tropospheric_scintillation_db(KA_DOWNLINK_HZ, elevation_deg) == pytest.approx(
        printed_db, abs=1e-9
    )


def test_the_tropospheric_scintillation_scales_with_frequency_and_vanishes_below_6_ghz() -> None:
    """ITU-R P.618 clause 2.4.1: the amplitude of the scintillation goes as f^(7/12). TR 38.811
    clause 6.6.6.2: it is considered above 6 GHz only."""
    at_14 = tropospheric_scintillation_db(14e9, 30.0)
    assert at_14 == pytest.approx(0.30 * (14.0 / 20.0) ** (7.0 / 12.0), abs=1e-9)
    assert tropospheric_scintillation_db(S_BAND_HZ, 30.0) == 0.0
    assert tropospheric_scintillation_db(KA_DOWNLINK_HZ, 25.0) == pytest.approx(0.30, abs=1e-9)
    # From 20 GHz upwards the table stands, as the link budgets of TR 38.821 take it at 30 GHz.
    assert tropospheric_scintillation_db(KA_UPLINK_HZ, 12.5) == pytest.approx(1.08, abs=1e-9)


def test_the_rain_attenuation_is_the_specific_attenuation_of_p_838() -> None:
    """ITU-R P.838-3, Table 5: at 20 GHz k_H = 0.09164, α_H = 1.0568, k_V = 0.09611 and α_V =
    0.9847; circular polarisation takes the mean of the two. γ_R = k·R^α."""
    horizontal = rain_specific_attenuation_db_per_km(
        KA_DOWNLINK_HZ, 50.0, polarization="horizontal"
    )
    vertical = rain_specific_attenuation_db_per_km(KA_DOWNLINK_HZ, 50.0, polarization="vertical")
    circular = rain_specific_attenuation_db_per_km(KA_DOWNLINK_HZ, 50.0, polarization="circular")
    assert horizontal == pytest.approx(0.09164 * 50.0**1.0568, rel=1e-3)
    assert vertical == pytest.approx(0.09611 * 50.0**0.9847, rel=1e-3)
    k = (0.09164 + 0.09611) / 2.0
    alpha = (0.09164 * 1.0568 + 0.09611 * 0.9847) / (0.09164 + 0.09611)
    assert circular == pytest.approx(k * 50.0**alpha, rel=1e-6)
    assert rain_specific_attenuation_db_per_km(S_BAND_HZ, 50.0, polarization="circular") < 0.01


def test_the_rain_coefficients_between_two_rows_follow_the_scales_of_p_838() -> None:
    """ITU-R P.838-3 gives the logarithm of k, and α itself, as functions of the logarithm of the
    frequency, and prints them every GHz (Table 5). Between two rows, k is therefore interpolated
    on its own scale and α linearly, in proportion to the logarithm of the frequency: midway
    between 6 and 7 GHz on that scale, at 6.48 GHz, k is the geometric mean of 0.0007056 and
    0.001915, where an arithmetic mean overshoots by a seventh."""
    midpoint_hz = math.sqrt(6.0 * 7.0) * 1e9
    k_h, alpha_h = rain_coefficients(midpoint_hz, "horizontal")
    k_v, alpha_v = rain_coefficients(midpoint_hz, "vertical")
    assert k_h == pytest.approx(math.sqrt(0.0007056 * 0.001915), rel=1e-9)
    assert k_v == pytest.approx(math.sqrt(0.0004878 * 0.001425), rel=1e-9)
    assert alpha_h == pytest.approx((1.5900 + 1.4810) / 2.0, rel=1e-9)
    assert alpha_v == pytest.approx((1.5728 + 1.4745) / 2.0, rel=1e-9)
    # A share of the way from 10 to 11 GHz, measured on the logarithm of the frequency.
    share = math.log(10.25 / 10.0) / math.log(11.0 / 10.0)
    k_h, alpha_h = rain_coefficients(10.25e9, "horizontal")
    assert k_h == pytest.approx(0.01217 * (0.01772 / 0.01217) ** share, rel=1e-9)
    assert alpha_h == pytest.approx(1.2571 + share * (1.2140 - 1.2571), rel=1e-9)


def test_rain_attenuation_grows_with_the_rate_and_falls_with_the_elevation() -> None:
    at_30 = ntn_channel.rain_attenuation_db(
        KA_DOWNLINK_HZ, 30.0, rain_rate_mm_h=50.0, latitude_deg=30.0
    )
    assert at_30 > 1.0
    assert (
        ntn_channel.rain_attenuation_db(
            KA_DOWNLINK_HZ, 10.0, rain_rate_mm_h=50.0, latitude_deg=30.0
        )
        > at_30
    )
    assert (
        ntn_channel.rain_attenuation_db(
            KA_DOWNLINK_HZ, 30.0, rain_rate_mm_h=10.0, latitude_deg=30.0
        )
        < at_30
    )
    assert (
        ntn_channel.rain_attenuation_db(KA_DOWNLINK_HZ, 30.0, rain_rate_mm_h=0.0, latitude_deg=30.0)
        == 0.0
    )
    # TR 38.811 clause 6.6.5: rain is negligible below 6 GHz.
    assert (
        ntn_channel.rain_attenuation_db(S_BAND_HZ, 30.0, rain_rate_mm_h=50.0, latitude_deg=30.0)
        < 0.1
    )


# ---------------------------------------------------------------------------
# TR 38.821 clause 6.1.3: the link budget
# ---------------------------------------------------------------------------


def test_the_link_budget_of_sc6_is_the_figure_of_table_6_1_3_3_1() -> None:
    """SC6, downlink: LEO-600, Set 1, Ka band, VSAT, 400 MHz. EIRP 60.0 dBm, G/T 15.9 dB/K, free
    space loss 179.1 dB at 30°, 0.5 dB of gas, 0.3 dB of scintillation and CNR 8.5 dB."""
    budget = calibration_link_budget(
        calibration_cases()[5], direction="downlink", channel_bandwidth_hz=400e6, elevation_deg=30.0
    )
    assert budget.eirp_dbm == pytest.approx(60.0, abs=0.1)
    assert budget.rx_g_over_t_db_per_k == pytest.approx(15.9, abs=0.1)
    assert budget.free_space_path_loss_db == pytest.approx(179.1, abs=0.1)
    assert budget.atmospheric_loss_db == pytest.approx(0.5, abs=0.1)
    assert budget.scintillation_loss_db == pytest.approx(0.3, abs=0.05)
    assert budget.shadowing_margin_db == 0.0
    assert budget.cnr_db == pytest.approx(8.5, abs=0.3)


def test_the_link_budget_of_sc4_is_the_figure_of_table_6_1_3_3_1() -> None:
    """SC4, uplink: GEO, Set 1, S band, handheld, 360 kHz. EIRP 23.0 dBm, G/T 19.0 dB/K, 190.6 dB,
    0.2 dB of gas, 3 dB of shadowing margin, 2.2 dB of scintillation and CNR −10.9 dB."""
    budget = calibration_link_budget(
        calibration_cases()[3], direction="uplink", channel_bandwidth_hz=360e3, elevation_deg=12.5
    )
    assert budget.eirp_dbm == pytest.approx(23.0, abs=0.1)
    assert budget.rx_g_over_t_db_per_k == pytest.approx(19.0, abs=0.1)
    assert budget.free_space_path_loss_db == pytest.approx(190.6, abs=0.1)
    assert budget.atmospheric_loss_db == pytest.approx(0.2, abs=0.1)
    assert budget.scintillation_loss_db == pytest.approx(2.2, abs=0.05)
    assert budget.shadowing_margin_db == 3.0
    assert budget.cnr_db == pytest.approx(-10.9, abs=0.3)
    assert budget.received_power_dbm == pytest.approx(
        23.0 - 190.6 - 0.2 - 3.0 - 2.2 + 51.0, abs=0.5
    )


def test_the_link_budget_of_sc1_uplink_is_the_figure_of_table_6_1_3_3_1() -> None:
    """SC1, uplink: GEO, Set 1, Ka band, VSAT, 400 MHz. EIRP 76.2 dBm, G/T 28.0 dB/K, 214.1 dB,
    1.1 dB of gas, 1.1 dB of scintillation and CNR 0.5 dB."""
    budget = calibration_link_budget(
        calibration_cases()[0], direction="uplink", channel_bandwidth_hz=400e6, elevation_deg=12.5
    )
    assert budget.eirp_dbm == pytest.approx(76.2, abs=0.1)
    assert budget.rx_g_over_t_db_per_k == pytest.approx(28.0, abs=0.1)
    assert budget.free_space_path_loss_db == pytest.approx(214.1, abs=0.1)
    assert budget.atmospheric_loss_db == pytest.approx(1.1, abs=0.1)
    assert budget.scintillation_loss_db == pytest.approx(1.1, abs=0.1)
    assert budget.cnr_db == pytest.approx(0.5, abs=0.3)


def test_cnir_combines_the_noise_and_the_interference() -> None:
    """TR 38.821 clause 6.1.3.1, equation 6.1.3.1-1: 1/CNIR = 1/CNR + 1/CIR."""
    budget = link_budget(
        tx_power_dbm=0.0,
        tx_gain_db=0.0,
        rx_gain_db=0.0,
        frequency_hz=S_BAND_HZ,
        slant_range_m=1000.0,
        bandwidth_hz=1e6,
        noise_figure_db=0.0,
        antenna_temperature_k=290.0,
        cir_db=10.0,
    )
    assert budget.cnir_db == pytest.approx(-10.0 * math.log10(10 ** (-budget.cnr_db / 10) + 0.1))
    noise_only = link_budget(
        tx_power_dbm=0.0,
        tx_gain_db=0.0,
        rx_gain_db=0.0,
        frequency_hz=S_BAND_HZ,
        slant_range_m=1000.0,
        bandwidth_hz=1e6,
        noise_figure_db=0.0,
        antenna_temperature_k=290.0,
        cir_db=float("inf"),
    )
    assert noise_only.cnir_db == pytest.approx(noise_only.cnr_db)
    assert noise_only.noise_power_dbm == pytest.approx(
        -174.0 + 10 * math.log10(1e6) + 0.006, abs=0.05
    )


# ---------------------------------------------------------------------------
# The ray from the satellite to the ground: TR 38.821 Table 6.1.1.1-6
# ---------------------------------------------------------------------------

GEO_ALTITUDE_M = 35786e3


def test_the_central_beam_of_the_geostationary_orbit_reaches_the_ground_at_45_degrees() -> None:
    """TR 38.821 Table 6.1.1.1-6 gives the central beam of the geostationary orbit the target of 45°
    of elevation and the boresight (0.107, 0) on the UV plane. The direction is printed to three
    digits, and the Earth of the model is the sphere of 6,371 km: 44.9°, within 0.2° of the target.
    The slant range is the one the place sees at that elevation."""
    slant_range_m, elevation_deg = ray_from_satellite(0.107, 0.0, GEO_ALTITUDE_M)
    assert elevation_deg == pytest.approx(45.0, abs=0.2)
    assert slant_range_m == pytest.approx(
        slant_range_m_at_elevation(GEO_ALTITUDE_M, elevation_deg), rel=1e-6
    )


@pytest.mark.parametrize("altitude_m", (600e3, 1200e3, GEO_ALTITUDE_M))
def test_a_ray_sent_at_the_nadir_comes_down_at_90_degrees_and_one_at_the_horizon_at_0(
    altitude_m: float,
) -> None:
    """The elevation at the ground runs from 90° under the satellite to 0° at the horizon of its
    footprint, where the sine of the off-nadir angle is R/(R + h); a direction beyond it misses the
    Earth and is refused."""
    _, at_nadir = ray_from_satellite(0.0, 0.0, altitude_m)
    assert at_nadir == pytest.approx(90.0, abs=1e-9)
    sine_at_horizon = EARTH_RADIUS_M / (EARTH_RADIUS_M + altitude_m)
    _, just_inside = ray_from_satellite(sine_at_horizon * (1.0 - 1e-9), 0.0, altitude_m)
    assert 0.0 <= just_inside < 0.01
    with pytest.raises(ValueError):
        ray_from_satellite(sine_at_horizon * (1.0 + 1e-9), 0.0, altitude_m)


@pytest.mark.parametrize(
    ("u", "v", "altitude_km"),
    (
        pytest.param(0.107, 0.0, 35786.0, id="GEO, the central beam"),
        pytest.param(0.0534, 0.0, 600.0, id="LEO-600, the far tier of Set 1 in Ka band"),
        pytest.param(0.0231, 0.0134, 1200.0, id="LEO-1200, the first tier"),
        pytest.param(0.1, -0.05, 35786.0, id="GEO, off both axes"),
    ),
)
def test_the_elevation_of_a_ray_is_the_one_the_place_it_reaches_sees(
    u: float, v: float, altitude_km: float
) -> None:
    """Two modules, one answer: the elevation ``ray_from_satellite`` returns is the elevation the
    place where the ray meets the Earth sees the satellite at, as ``orbits.elevation_deg`` reads
    it from the two positions. The ray meets the sphere of 6,371 km."""
    altitude_m = altitude_km * 1000.0
    satellite_m = np.asarray([0.0, 0.0, EARTH_RADIUS_M + altitude_m])
    direction = np.asarray([u, v, -math.sqrt(1.0 - u * u - v * v)])
    slant_range_m, elevation_deg = ray_from_satellite(u, v, altitude_m)
    ground_m = satellite_m + slant_range_m * direction
    assert np.linalg.norm(ground_m) == pytest.approx(EARTH_RADIUS_M, rel=1e-9)
    latitude_deg = math.degrees(math.asin(ground_m[2] / EARTH_RADIUS_M))
    longitude_deg = math.degrees(math.atan2(ground_m[1], ground_m[0]))
    seen = elevation_seen_from(satellite_m, latitude_deg, longitude_deg)
    assert elevation_deg == pytest.approx(seen, abs=1e-6)


def test_the_elevation_falls_from_the_nadir_towards_the_edge_of_the_footprint() -> None:
    """The further a beam points from the nadir, the lower the place it reaches sees the satellite;
    the low orbit, which sees a small part of the Earth, stays high over its whole layout, and the
    geostationary orbit, whose footprint reaches 8.7° of latitude, ends low."""
    low = [ray_from_satellite(u, 0.0, 600e3)[1] for u in (0.0, 0.0267, 0.0534, 0.0672)]
    assert low[0] == 90.0
    assert low[0] > low[1] > low[2] > low[3] > 85.0
    high = [ray_from_satellite(u, 0.0, GEO_ALTITUDE_M)[1] for u in (0.0, 0.107, 0.14, 0.15)]
    assert high[0] > high[1] > high[2] > high[3] > 3.0


# ---------------------------------------------------------------------------
# TR 38.821 clause 6.1.1: the coupling loss of the calibration cases
# ---------------------------------------------------------------------------

#: TR 38.821 Table 6.1.1.2-1, the coupling loss of the downlink at 5, 50 and 95 percent.
DL_COUPLING_LOSS = {
    "SC1": (109.3, 113.6, 117.9),
    "SC2": (109.2, 113.6, 118.0),
    "SC3": (109.3, 113.7, 118.0),
    "SC4": (138.0, 140.3, 142.5),
    "SC5": (138.0, 140.3, 142.5),
    "SC6": (96.2, 97.5, 98.9),
    "SC7": (96.2, 97.5, 98.9),
    "SC8": (96.2, 97.5, 98.9),
    "SC9": (123.7, 125.3, 127.0),
    "SC10": (123.7, 125.3, 127.0),
    "SC11": (102.2, 103.5, 105.0),
    "SC12": (102.2, 103.5, 105.0),
    "SC13": (102.2, 103.5, 105.0),
    "SC14": (129.8, 131.3, 133.0),
    "SC15": (129.8, 131.4, 133.0),
    "SC16": (117.3, 121.7, 126.0),
    "SC17": (117.3, 121.7, 126.0),
    "SC18": (117.4, 121.8, 126.1),
    "SC19": (143.4, 145.8, 148.1),
    "SC20": (143.4, 145.8, 148.1),
    "SC21": (100.3, 105.5, 111.1),
    "SC22": (100.3, 105.5, 111.1),
    "SC23": (100.4, 105.6, 111.1),
    "SC24": (129.8, 131.5, 133.3),
    "SC25": (129.8, 131.5, 133.3),
    "SC26": (106.1, 111.6, 117.3),
    "SC27": (106.1, 111.6, 117.2),
    "SC28": (106.2, 111.6, 117.3),
    "SC29": (135.8, 137.6, 139.4),
    "SC30": (135.8, 137.6, 139.4),
}

#: TR 38.821 Table 6.1.1.2-2, the coupling loss of the uplink at 5, 50 and 95 percent.
UL_COUPLING_LOSS = {
    "SC1": (109.2, 113.5, 117.8),
    "SC2": (109.2, 113.5, 117.8),
    "SC3": (109.2, 113.5, 117.8),
    "SC4": (137.9, 140.2, 142.5),
    "SC5": (138.0, 140.3, 142.5),
    "SC6": (96.1, 97.4, 98.8),
    "SC7": (96.1, 97.4, 98.8),
    "SC8": (96.1, 97.4, 98.8),
    "SC9": (123.7, 125.3, 127.1),
    "SC10": (123.7, 125.4, 127.1),
    "SC11": (102.2, 103.4, 104.8),
    "SC12": (102.2, 103.4, 104.8),
    "SC13": (102.2, 103.4, 104.8),
    "SC14": (129.7, 131.4, 133.1),
    "SC15": (129.7, 131.4, 133.1),
    "SC16": (117.2, 121.5, 125.8),
    "SC17": (117.2, 121.5, 125.8),
    "SC18": (117.2, 121.5, 125.8),
    "SC19": (143.4, 145.7, 148.1),
    "SC20": (143.4, 145.7, 148.1),
    "SC21": (100.1, 105.4, 111.0),
    "SC22": (100.1, 105.4, 111.0),
    "SC23": (100.1, 105.4, 111.0),
    "SC24": (129.8, 131.5, 133.4),
    "SC25": (129.8, 131.6, 133.4),
    "SC26": (106.0, 111.4, 117.1),
    "SC27": (106.0, 111.4, 117.1),
    "SC28": (106.0, 111.4, 117.1),
    "SC29": (135.8, 137.6, 139.5),
    "SC30": (135.8, 137.6, 139.5),
}


def a_seed(case_id: str, direction: str) -> SeededRng:
    return SeededRng(2024, f"ntn-calibration/{case_id}/{direction}")


@pytest.mark.parametrize("case", calibration_cases(), ids=lambda case: case.case_id)
def test_the_median_coupling_loss_of_the_downlink_is_within_2_db_of_tr_38_821(
    case: ntn_channel.CalibrationCase,
) -> None:
    """The pass of ADR-0015: the median of the downlink coupling loss within 2 dB of the 50 percent
    column of Table 6.1.1.2-1, for every case of Table 6.1.1.1-9. The terminals stand as the report
    places them: uniform over the area of each of the 19 beams, in line of sight, under a clear sky,
    with the shadowing of a rural link and the gases of the atmosphere."""
    statistics = coupling_loss_statistics(
        case, rng=a_seed(case.case_id, "downlink"), ues_per_beam=40
    )
    printed_5, printed_50, printed_95 = DL_COUPLING_LOSS[case.case_id]
    assert abs(statistics.percentile_50_db - printed_50) <= 2.0, (
        f"{case.case_id}: the model gives {statistics.percentile_5_db:.1f},"
        f" {statistics.percentile_50_db:.1f}, {statistics.percentile_95_db:.1f} dB where the report"
        f" prints {printed_5}, {printed_50}, {printed_95}"
    )
    assert statistics.percentile_5_db < statistics.percentile_50_db < statistics.percentile_95_db


@pytest.mark.parametrize("case", calibration_cases(), ids=lambda case: case.case_id)
def test_the_median_coupling_loss_of_the_uplink_is_set_beside_tr_38_821(
    case: ntn_channel.CalibrationCase,
) -> None:
    """The uplink is set beside Table 6.1.1.2-2 and reported; it is not part of the pass."""
    statistics = coupling_loss_statistics(case, rng=a_seed(case.case_id, "uplink"), ues_per_beam=40)
    printed_5, printed_50, printed_95 = UL_COUPLING_LOSS[case.case_id]
    assert abs(statistics.percentile_50_db - printed_50) <= 2.0, (
        f"{case.case_id}: the model gives {statistics.percentile_5_db:.1f},"
        f" {statistics.percentile_50_db:.1f}, {statistics.percentile_95_db:.1f} dB where the report"
        f" prints {printed_5}, {printed_50}, {printed_95}"
    )


def test_the_geometric_spread_of_the_coupling_loss_at_leo_600_is_set_beside_the_report_s() -> None:
    """SC6: the report prints 96.2, 97.5 and 98.9 dB. Without shadowing the model's spread is
    geometry alone — 96.1, 97.2 and 98.4 dB: the terminals stand anywhere in the cell of their
    beam, where the satellite's gain falls by 3 dB from the axis to the corner, and the median of
    a uniform area over the hexagon sits 1.2 dB below the axis."""
    case = calibration_cases()[5]
    statistics = coupling_loss_statistics(
        case, rng=a_seed("SC6-geometry", "downlink"), ues_per_beam=600, shadowing_std_db=0.0
    )
    assert statistics.percentile_5_db == pytest.approx(96.1, abs=0.2)
    assert statistics.percentile_50_db == pytest.approx(97.2, abs=0.2)
    assert statistics.percentile_95_db == pytest.approx(98.4, abs=0.2)


#: The cases of Set 1 in the low orbits with a VSAT in Ka band. Their beams are the narrowest of
#: the report, so their terminals all stand near the zenith.
SET_1_LOW_ORBIT_VSAT_CASES = ("SC6", "SC7", "SC8", "SC11", "SC12", "SC13")


@pytest.mark.parametrize("case_id", SET_1_LOW_ORBIT_VSAT_CASES)
def test_the_set_1_low_orbit_vsat_cases_hold_the_spread_the_report_prints(case_id: str) -> None:
    """TR 38.811 Table 6.6.2-3, Ka band, rural, in line of sight: the deviation of the shadowing is
    0.4 dB at 90° and 3.6 dB at 80°. The beams of Set 1 in Ka band are narrow, and every terminal
    of their 19 cells stands between about 85.4° and 90° of elevation, nearest the row at 90°. So
    the loss spreads as the report prints it — about 1.4 dB either side of the median — in both
    directions, not several times that."""
    case = calibration_cases()[int(case_id[2:]) - 1]
    for direction, printed in (
        ("downlink", DL_COUPLING_LOSS[case_id]),
        ("uplink", UL_COUPLING_LOSS[case_id]),
    ):
        statistics = coupling_loss_statistics(
            case, rng=a_seed(case_id, direction), direction=direction, ues_per_beam=200
        )
        model = (
            statistics.percentile_5_db,
            statistics.percentile_50_db,
            statistics.percentile_95_db,
        )
        for value, figure in zip(model, printed, strict=True):
            assert abs(value - figure) <= 0.4, (
                f"{case_id} {direction}: the model gives {model[0]:.1f}, {model[1]:.1f},"
                f" {model[2]:.1f} dB where the report prints {printed}"
            )


def test_every_terminal_of_the_set_1_low_orbit_cells_stands_high() -> None:
    """Where the terminals of the narrowest beams stand: for both low orbits every terminal drawn
    into the 19 cells of Set 1 in Ka band sees the satellite above 85°, where the rows at 80° and
    90° of TR 38.811 Table 6.6.2-3 meet; the corner of the farthest cell, the lowest point of all,
    is at about 85.8° from 600 km and 85.4° from 1,200 km."""
    for altitude_km in (600.0, 1200.0):
        boresights = beam_boresights(
            altitude_km, parameter_set=SatelliteParameterSet.SET_1, band="Ka"
        )
        hpbw_deg = payload_parameters(SatelliteParameterSet.SET_1, "LEO-600", "Ka").hpbw_deg
        rng = SeededRng(2024, f"cells/{altitude_km:g}")
        elevations = []
        for u_beam, v_beam in boresights:
            for _ in range(50):
                u, v = draw_terminal_in_cell(
                    rng, float(u_beam), float(v_beam), half_power_beamwidth_deg=hpbw_deg
                )
                elevations.append(ray_from_satellite(u, v, altitude_km * 1000.0)[1])
        assert min(elevations) > 85.0
        assert max(elevations) <= 90.0
        spacing = adjacent_beam_spacing(hpbw_deg)
        corner_radius = math.sin(math.radians(hpbw_deg / 2.0))
        far_corner = ray_from_satellite(
            2.0 * spacing + corner_radius * math.cos(math.radians(30.0)),
            corner_radius * math.sin(math.radians(30.0)),
            altitude_km * 1000.0,
        )[1]
        assert far_corner == pytest.approx(85.8 if altitude_km == 600.0 else 85.4, abs=0.05)
        assert far_corner < min(elevations)


def test_no_terminal_of_a_beam_s_cell_is_nearer_to_another_beam() -> None:
    """TR 38.821 Table 6.1.1.1-5 places the terminals uniformly over the Voronoi cell of each beam,
    the cell being defined by the beam centres (Table 6.1.1.1-4). So every terminal drawn into a
    beam's cell is nearer to that beam's centre than to any other beam's, and stands within the
    corner radius of the cell — the half-power contour of the beam."""
    boresights = beam_boresights(600.0, parameter_set=SatelliteParameterSet.SET_1, band="Ka")
    hpbw_deg = payload_parameters(SatelliteParameterSet.SET_1, "LEO-600", "Ka").hpbw_deg
    rng = SeededRng(11, "cells")
    for u_beam, v_beam in boresights:
        own = np.asarray([u_beam, v_beam])
        others = np.asarray([row for row in boresights if tuple(row) != tuple(own)])
        for _ in range(400):
            u, v = draw_terminal_in_cell(
                rng, float(u_beam), float(v_beam), half_power_beamwidth_deg=hpbw_deg
            )
            point = np.asarray([u, v])
            to_own = np.linalg.norm(point - own)
            assert to_own <= math.sin(math.radians(hpbw_deg / 2.0)) * (1.0 + 1e-9)
            assert np.min(np.linalg.norm(others - point, axis=1)) > to_own


def test_the_same_seed_gives_the_same_distribution_twice() -> None:
    case = calibration_cases()[10]
    first = coupling_loss_samples(case, rng=SeededRng(7, "calibration"), ues_per_beam=10)
    again = coupling_loss_samples(case, rng=SeededRng(7, "calibration"), ues_per_beam=10)
    other = coupling_loss_samples(case, rng=SeededRng(8, "calibration"), ues_per_beam=10)
    np.testing.assert_array_equal(first, again)
    assert first.shape == (19 * 10,)
    assert not np.array_equal(first, other)


def test_the_beam_layout_holds_whole_tiers() -> None:
    """A hexagonal layout holds 1 + 3·t·(t + 1) beams: one central beam and whole tiers about it,
    at the spacing of TR 38.821; another count is refused."""
    nineteen = beam_boresights(600.0, parameter_set=SatelliteParameterSet.SET_1, band="Ka")
    assert nineteen.shape == (19, 2)
    assert nineteen[0] == pytest.approx((0.0, 0.0))
    radii = np.hypot(nineteen[:, 0], nineteen[:, 1])
    assert radii[1] == pytest.approx(0.0267, rel=1e-2)
    # The second tier has six beams at sqrt(3) spacings and six at two spacings from the centre.
    assert sorted(set(np.round(radii[1:], 6))) == pytest.approx([0.0267, 0.0462, 0.0534], rel=1e-2)
    thirty_seven = beam_boresights(
        600.0, parameter_set=SatelliteParameterSet.SET_1, band="Ka", beam_count=37
    )
    assert thirty_seven.shape == (37, 2)
    with pytest.raises(ValueError):
        beam_boresights(600.0, parameter_set=SatelliteParameterSet.SET_1, band="Ka", beam_count=12)
    geo = beam_boresights(35786.0, parameter_set=SatelliteParameterSet.SET_1, band="Ka")
    assert geo[0] == pytest.approx((0.107, 0.0))


def test_the_cases_are_the_thirty_of_table_6_1_1_1_9() -> None:
    cases = calibration_cases()
    assert [case.case_id for case in cases] == [f"SC{index}" for index in range(1, 31)]
    assert cases[0].orbit == "GEO" and cases[0].parameter_set is SatelliteParameterSet.SET_1
    assert cases[0].terminal is TerminalKind.VSAT and cases[0].band == "Ka"
    assert cases[5].orbit == "LEO-600" and cases[10].orbit == "LEO-1200"
    assert cases[3].terminal is TerminalKind.HANDHELD and cases[3].band == "S"
    assert cases[15].parameter_set is SatelliteParameterSet.SET_2
    assert cases[0].central_beam_elevation_deg == 45.0
    assert cases[5].central_beam_elevation_deg == 90.0


# ---------------------------------------------------------------------------
# The four presets name the parameters their links use
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("builder", BUILTIN_CONSTELLATION_BUILDERS, ids=lambda b: b.__name__)
def test_every_preset_names_the_parameters_its_service_link_uses(
    builder: ConstellationBuilder,
) -> None:
    constellation = builder()
    for band in ("L", "S", "Ku", "Ka"):
        link = service_link_parameters(constellation, band=band)
        assert link.band == band
        assert link.downlink_hz > 0 and link.uplink_hz > 0
        assert link.sources
        expected = {
            "S": Provenance.TABULATED,
            "Ka": Provenance.TABULATED,
            "Ku": Provenance.INTERPOLATED,
            "L": Provenance.EXTRAPOLATED,
        }[band]
        assert link.channel_provenance is expected
        assert link.beam_count == 19
        assert link.terminal.kind in (TerminalKind.HANDHELD, TerminalKind.VSAT)
        assert all(
            link.payload.beam_diameter_km(altitude_km) > 0 for altitude_km in link.altitudes_km
        )


def test_the_starlink_preset_serves_in_ku_band_with_the_leo_600_antenna() -> None:
    link = service_link_parameters(build_starlink_gen1_constellation(), band="Ku")
    assert link.channel_provenance is Provenance.INTERPOLATED
    assert link.terminal.kind is TerminalKind.VSAT
    assert link.altitudes_km == (540.0, 550.0, 560.0, 570.0)
    assert "600 km" in link.payload_source
    assert "assumption" in link.payload_source
    # No set is tabulated in Ku band: the S-band aperture of the set, 2 m, is used at 11 GHz.
    assert link.payload.downlink_aperture_m == 2.0
    assert "derived" in link.payload.source
    assert link.payload.hpbw_deg == pytest.approx(half_power_beamwidth_deg(2.0, 11e9), rel=1e-9)


def test_the_geo_preset_serves_in_s_band_with_the_geo_antenna() -> None:
    link = service_link_parameters(build_geo_constellation(), band="S")
    assert link.channel_provenance is Provenance.TABULATED
    assert link.terminal.kind is TerminalKind.HANDHELD
    assert link.payload.tx_max_gain_db == 51.0
    assert link.altitudes_km == (35786.0,)


def test_a_constellation_of_two_altitudes_names_both() -> None:
    """The antenna a preset names holds for every shell; the altitudes of the shells are listed so
    that each makes its own footprint."""
    leo = build_leo_1200_constellation()
    mixed = leo.model_copy(
        update={"shells": (*leo.shells, *build_meo_10000_constellation().shells)}
    )
    link = service_link_parameters(mixed, band="S")
    assert link.altitudes_km == (1200.0, 10000.0)
    assert link.payload.beam_diameter_km(1200.0) < link.payload.beam_diameter_km(10000.0)
