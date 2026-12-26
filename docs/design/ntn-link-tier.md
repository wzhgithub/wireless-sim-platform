# The tier of links: the channel, the antenna and the link budget

This note records what the first half of the tier of links holds (N3a; Q17, Q18, Q33, Q49 and
Q51 of `redesign-deploy-ntn-grill.md`; ADR-0015), where each figure comes from, and how the model
stands against the figures 3GPP prints. The code is `wsim/engine_ref/ntn_channel.py`, a module of
pure functions beside `wsim/engine_ref/orbits.py`; nothing in it judges a packet. The second half
of the tier — the delay and the Doppler in the adjudication of a packet, the transparent payload as
one path, the policy of handover — is built after it, once the satellite nodes are in the engine.

## What the module holds

Every function names the table or the clause it implements. The sources are TR 38.811 V15.4.0 and
TR 38.821 V16.2.0, read from the reports themselves (the `.doc` files of the 3GPP archive; their
equations are embedded objects and preview images, which were decoded to be read), and, where
TR 38.811 sends the reader on, ITU-R P.676, P.838 and P.618.

| Part | Functions | Source |
| --- | --- | --- |
| The antenna | `circular_aperture_pattern_db`, `aperture_max_gain_db`, `half_power_beamwidth_deg`, `circular_aperture_gain_db`, `beam_gain_db`, `beam_footprint_diameter_m`, `adjacent_beam_spacing`, `beam_boresights` | TR 38.811 clause 6.4.1: the normalised pattern of a circular aperture, `4·(J1(ka sin θ)/(ka sin θ))²`, `ka` being the wavelengths on the circumference of the aperture. TR 38.821 Tables 6.1.1.1-4 and 6.1.1.1-6: the hexagonal layout of beams on the UV plane, spaced by `sqrt(3)·sin(HPBW/2)`, in whole tiers about a central beam (19 by default, as the count is a parameter of a preset, Q51) |
| The satellite and its terminals | `payload_parameters`, `terminal_parameters`, `g_over_t_db_per_k` | TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2 (two sets of satellite parameters for the geostationary orbit and the low orbits at 600 km and 1,200 km, in S and Ka band) and Table 6.1.1.1-3 (the VSAT of 60 cm and the handheld) |
| Line of sight, shadowing, clutter | `large_scale_parameters`, `draw_shadow_fading_db`, `basic_path_loss_db` | TR 38.811 Table 6.6.1-1 (the probability of line of sight by environment and elevation, taken at the nearest elevation tabulated) and Tables 6.6.2-1 to 6.6.2-3 (the deviation of the shadowing in and out of line of sight, and the clutter loss out of line of sight); equation 6.6-4 |
| The gases | `zenith_gas_attenuation_db`, `atmospheric_gas_attenuation_db` | TR 38.811 clause 6.6.4 and equation 6.6-8: the zenith attenuation over the sine of the elevation, for the reference atmosphere of 288.15 K, 1013.25 hPa and 7.5 g/m³, by Annex 2 of ITU-R P.676 in closed form (the edition of 2013; the editions of 2016 and 2019 keep its equivalent heights with a line-by-line sum) |
| The rain | `rain_coefficients`, `rain_specific_attenuation_db_per_km`, `rain_attenuation_db` | TR 38.811 clause 6.6.5 (clear sky is the baseline; rain is negligible below 6 GHz), ITU-R P.838-3 Table 5 and ITU-R P.618 clause 2.2.1.1 |
| The scintillations | `ionospheric_scintillation_db`, `tropospheric_scintillation_db` | TR 38.811 clause 6.6.6.1.4 (`A_IS = P_fluc/√2`, scaled from 4 GHz by `(f/4)^−1.5`; 2.2 dB in S band) and Table 6.6.6.2.1-1 (the tropospheric loss at 99 percent of the time at 20 GHz), with the law `f^(7/12)` of ITU-R P.618 clause 2.4.1 below 20 GHz |
| The bands | `BAND_FREQUENCIES`, `band_provenance` | Q33: S and Ka as the reports tabulate them; Ku interpolated and L extrapolated on the logarithm of the frequency, and marked so |
| The link budget | `link_budget`, `cnir_db`, `calibration_link_budget` | TR 38.821 clause 6.1.3.1 (equations 6.1.3.1-1 to 6.1.3.1-6) and Table 6.1.3.2-1 |
| The calibration | `calibration_cases`, `coupling_loss_samples`, `coupling_loss_statistics`, `ray_from_satellite` | TR 38.821 Table 6.1.1.1-9 (the thirty cases) and Table 6.1.1.1-5 (the placing of the terminals) |

The presets name the parameters their service links use in each band: `service_link_parameters`
in `presets_examples/constellations.py` returns, for a constellation and a band, the frequencies,
the antenna, the terminal and the count of beams, with the source of every figure and every
assumption marked so. No contract was changed: the `Constellation` holds no field for a beam count,
an antenna set or the switches of the channel model yet, and these stay with the presets until the
engine's nodes work names them.

## Conventions

* Positions and frames are those of `orbits.py`: the Earth is the sphere of 6,371 km, positions are
  in metres in the frame fixed to the Earth.
* A beam is pointed by its boresight on the satellite's UV plane (TR 38.821 Table 6.1.1.1-4):
  `u` and `v` are direction cosines about the line towards the centre of the Earth, and a direction
  `(u, v)` is the unit vector `(u, v, −sqrt(1 − u² − v²))`. The central beam is at `(0, 0)` for a low
  orbit and at `(0.107, 0)` — the elevation of 45° — for the geostationary orbit.
* The two functions that draw take a `DeterministicRng` of the platform; the same seed gives the
  same distribution twice.
* A table is read at the elevation nearest the one tabulated; a tie goes to the higher elevation,
  the smaller loss.

## The model against the figures of 3GPP

### What counts as checked

The pass of ADR-0015: for the S-band and Ka-band cases of TR 38.821 Table 6.1.1.1-9, the median
of the coupling loss within 2 dB of the 50 percent column of Table 6.1.1.2-1 (downlink).
The model's worst case is 0.64 dB from the report, over the thirty cases; the uplink, set beside Table
6.1.1.2-2 and not part of the pass, is within 0.46 dB. Each is held by
`tests/test_satellite/test_ntn_channel.py`.

| Case | Orbit, set, terminal, band | Downlink, report | Downlink, model | Δ median | Uplink, report | Uplink, model | Δ median |
| --- | --- | --- | --- | --- | --- | --- |
| SC1 | GEO, Set 1, VSAT, Ka | 109.3 / 113.6 / 117.9 | 108.1 / 113.1 / 118.1 | −0.51 | 109.2 / 113.5 / 117.8 | 108.0 / 113.3 / 118.2 | −0.25 |
| SC2 | GEO, Set 1, VSAT, Ka | 109.2 / 113.6 / 118.0 | 108.1 / 113.4 / 118.8 | −0.22 | 109.2 / 113.5 / 117.8 | 108.2 / 113.3 / 118.3 | −0.23 |
| SC3 | GEO, Set 1, VSAT, Ka | 109.3 / 113.7 / 118.0 | 108.2 / 113.1 / 118.3 | −0.64 | 109.2 / 113.5 / 117.8 | 108.0 / 113.2 / 118.5 | −0.32 |
| SC4 | GEO, Set 1, handheld, S | 138.0 / 140.3 / 142.5 | 138.3 / 140.2 / 142.0 | −0.09 | 137.9 / 140.2 / 142.5 | 138.4 / 140.2 / 142.1 | +0.05 |
| SC5 | GEO, Set 1, handheld, S | 138.0 / 140.3 / 142.5 | 138.4 / 140.2 / 142.0 | −0.07 | 138.0 / 140.3 / 142.5 | 138.2 / 140.2 / 142.1 | −0.10 |
| SC6 | LEO-600, Set 1, VSAT, Ka | 96.2 / 97.5 / 98.9 | 91.7 / 97.3 / 102.9 | −0.18 | 96.1 / 97.4 / 98.8 | 91.9 / 97.3 / 103.0 | −0.13 |
| SC7 | LEO-600, Set 1, VSAT, Ka | 96.2 / 97.5 / 98.9 | 91.4 / 97.2 / 103.0 | −0.26 | 96.1 / 97.4 / 98.8 | 91.4 / 97.2 / 103.0 | −0.22 |
| SC8 | LEO-600, Set 1, VSAT, Ka | 96.2 / 97.5 / 98.9 | 91.2 / 97.2 / 102.9 | −0.25 | 96.1 / 97.4 / 98.8 | 91.5 / 97.3 / 103.2 | −0.14 |
| SC9 | LEO-600, Set 1, handheld, S | 123.7 / 125.3 / 127.0 | 123.2 / 125.3 / 127.5 | +0.05 | 123.7 / 125.3 / 127.1 | 123.2 / 125.4 / 127.6 | +0.08 |
| SC10 | LEO-600, Set 1, handheld, S | 123.7 / 125.3 / 127.0 | 123.2 / 125.4 / 127.6 | +0.05 | 123.7 / 125.4 / 127.1 | 123.4 / 125.4 / 127.6 | −0.02 |
| SC11 | LEO-1200, Set 1, VSAT, Ka | 102.2 / 103.5 / 105.0 | 98.0 / 103.1 / 108.8 | −0.36 | 102.2 / 103.4 / 104.8 | 98.1 / 103.3 / 109.1 | −0.14 |
| SC12 | LEO-1200, Set 1, VSAT, Ka | 102.2 / 103.5 / 105.0 | 98.0 / 103.2 / 109.1 | −0.28 | 102.2 / 103.4 / 104.8 | 97.7 / 103.2 / 108.9 | −0.19 |
| SC13 | LEO-1200, Set 1, VSAT, Ka | 102.2 / 103.5 / 105.0 | 97.9 / 103.2 / 108.8 | −0.31 | 102.2 / 103.4 / 104.8 | 97.8 / 103.2 / 108.8 | −0.20 |
| SC14 | LEO-1200, Set 1, handheld, S | 129.8 / 131.3 / 133.0 | 129.6 / 131.3 / 133.3 | +0.05 | 129.7 / 131.4 / 133.1 | 129.7 / 131.4 / 133.3 | −0.00 |
| SC15 | LEO-1200, Set 1, handheld, S | 129.8 / 131.4 / 133.0 | 129.6 / 131.4 / 133.1 | −0.02 | 129.7 / 131.4 / 133.1 | 129.6 / 131.4 / 133.2 | −0.00 |
| SC16 | GEO, Set 2, VSAT, Ka | 117.3 / 121.7 / 126.0 | 115.7 / 121.2 / 126.3 | −0.48 | 117.2 / 121.5 / 125.8 | 116.1 / 121.2 / 126.5 | −0.27 |
| SC17 | GEO, Set 2, VSAT, Ka | 117.3 / 121.7 / 126.0 | 116.2 / 121.2 / 126.3 | −0.49 | 117.2 / 121.5 / 125.8 | 116.2 / 121.3 / 126.0 | −0.22 |
| SC18 | GEO, Set 2, VSAT, Ka | 117.4 / 121.8 / 126.1 | 115.9 / 121.2 / 126.4 | −0.56 | 117.2 / 121.5 / 125.8 | 115.8 / 121.0 / 126.2 | −0.46 |
| SC19 | GEO, Set 2, handheld, S | 143.4 / 145.8 / 148.1 | 143.9 / 145.7 / 147.5 | −0.07 | 143.4 / 145.7 / 148.1 | 143.9 / 145.7 / 147.6 | +0.04 |
| SC20 | GEO, Set 2, handheld, S | 143.4 / 145.8 / 148.1 | 143.9 / 145.7 / 147.6 | −0.12 | 143.4 / 145.7 / 148.1 | 143.9 / 145.7 / 147.6 | −0.02 |
| SC21 | LEO-600, Set 2, VSAT, Ka | 100.3 / 105.5 / 111.1 | 100.2 / 105.2 / 110.6 | −0.29 | 100.1 / 105.4 / 111.0 | 100.1 / 105.3 / 110.8 | −0.10 |
| SC22 | LEO-600, Set 2, VSAT, Ka | 100.3 / 105.5 / 111.1 | 100.0 / 105.2 / 110.3 | −0.32 | 100.1 / 105.4 / 111.0 | 99.9 / 105.3 / 110.7 | −0.13 |
| SC23 | LEO-600, Set 2, VSAT, Ka | 100.4 / 105.6 / 111.1 | 100.2 / 105.3 / 111.0 | −0.27 | 100.1 / 105.4 / 111.0 | 100.3 / 105.3 / 110.5 | −0.11 |
| SC24 | LEO-600, Set 2, handheld, S | 129.8 / 131.5 / 133.3 | 129.3 / 131.5 / 134.0 | +0.05 | 129.8 / 131.5 / 133.4 | 129.2 / 131.6 / 133.8 | +0.11 |
| SC25 | LEO-600, Set 2, handheld, S | 129.8 / 131.5 / 133.3 | 129.4 / 131.6 / 133.9 | +0.07 | 129.8 / 131.6 / 133.4 | 129.4 / 131.6 / 133.9 | −0.03 |
| SC26 | LEO-1200, Set 2, VSAT, Ka | 106.1 / 111.6 / 117.3 | 106.3 / 111.3 / 116.5 | −0.32 | 106.0 / 111.4 / 117.1 | 106.1 / 111.3 / 116.7 | −0.10 |
| SC27 | LEO-1200, Set 2, VSAT, Ka | 106.1 / 111.6 / 117.2 | 106.5 / 111.3 / 116.5 | −0.28 | 106.0 / 111.4 / 117.1 | 106.0 / 111.2 / 116.5 | −0.23 |
| SC28 | LEO-1200, Set 2, VSAT, Ka | 106.2 / 111.6 / 117.3 | 106.2 / 111.5 / 116.8 | −0.13 | 106.0 / 111.4 / 117.1 | 106.0 / 111.4 / 116.8 | −0.02 |
| SC29 | LEO-1200, Set 2, handheld, S | 135.8 / 137.6 / 139.4 | 135.2 / 137.6 / 140.0 | −0.05 | 135.8 / 137.6 / 139.5 | 135.1 / 137.6 / 140.1 | −0.02 |
| SC30 | LEO-1200, Set 2, handheld, S | 135.8 / 137.6 / 139.4 | 135.3 / 137.6 / 140.0 | −0.01 | 135.8 / 137.6 / 139.5 | 135.3 / 137.6 / 140.1 | −0.01 |

Each figure is the loss at 5 / 50 / 95 percent of the terminals, in dB. The model's column comes
from 100 terminals in each of the 19 beams, in line of sight under a clear sky, with the shadowing
of a rural link drawn at each terminal's own elevation.

### The figure that is not reproduced

The 5 and 95 percent columns stand within about a decibel of the report's for 24 of the 30 cases,
in both directions. The six that do not are the low-orbit VSAT cases with Set 1 — SC6, SC7, SC8,
SC11, SC12 and SC13. The report prints a spread of about 1.4 dB either side of the median
(96.2 / 97.5 / 98.9 at 600 km; 102.2 / 103.5 / 105.0 at 1,200 km); the model prints 5.6 dB
(91.7 / 97.3 / 102.9; 98.0 / 103.1 / 108.8).

The cause is in TR 38.811 Table 6.6.2-3, the rural scenario in Ka band and in line of sight: the
deviation of the shadowing is 3.6 dB at 80° of elevation and 0.4 dB at 90°. With the narrow beams
of Set 1 the twelve beams of the outer tier of the 19 put their terminals near 83° of elevation,
where the nearest row printed is the one at 80°; they draw 3.6 dB, and the loss spreads. (The six
beams of the first tier sit near 87°, nearest the row at 90°.)
Without any shadowing the model gives 96.1 / 97.2 / 98.5 for SC6, within 0.4 dB of the report's
three figures. So the report's figures for these six cases are consistent with a deviation near
0.4 dB — the row at 90° — or with none, and not with the table as it stands read at each
terminal's elevation. What the report assumed is not stated. The same reading reproduces the wide
spread the report prints for the same cases with Set 2 (SC21 to SC23 and SC26 to SC28), whose wider
beams put the terminals of the outer tiers lower still; and the medians, which the pass is about,
are the same either way. The model keeps the literal reading as its default, because that is what
the table says and what the engine will apply to a terminal at its own elevation; a caller sets one
deviation for all terminals with `shadowing_std_db`.

### Other figures, point by point

* The beamwidths of the two sets (TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2): the pattern of
  clause 6.4.1 read at its half-power points gives 0.402° for 22 m in S band where the report prints
  0.4011°, and so on, within 0.5 percent for all eight.
* The adjacent beam spacing (Table 6.1.1.1-6): within 2 percent, the report printing two
  significant digits.
* The beam diameters at the nadir (Notes 2 of the two tables, informative): within 10 percent.
* The atmospheric loss (TR 38.821 Table 6.1.3.3-1): 1.2 dB at 12.5° and 0.5 dB at 30° at 20 GHz,
  0.2 and 0.1 dB at 2 GHz, 1.1 and 0.5 dB at 30 GHz — the model lands within the rounding of 0.1 dB
  of every figure of that column.
* Three link budgets of Table 6.1.3.3-1 (SC6 downlink, SC4 uplink, SC1 uplink): the EIRP, the
  G/T, the free space loss, the losses and the CNR within 0.3 dB.
* The shadowing and clutter of Tables 6.6.2-1 to 6.6.2-3 and the probability of line of sight of
  Table 6.6.1-1: every printed figure.

## Assumptions the presets make

* The representative frequencies of Ku band (11 GHz on the downlink and 14 GHz on the uplink) and
  of L band (1.5 and 1.6 GHz), within the ranges Q33 names.
* The antenna of a preset whose altitude the report does not tabulate: Starlink's shells take the
  set of the orbit at 600 km, the nearest tabulated altitude; the preset at 10,000 km takes the set
  of the geostationary orbit, whose aperture makes a cell of 70 km from that altitude where the
  aperture of a low orbit would make one of 770 km.
* The antenna in L band and Ku band: the aperture the set gives S band, used at the band's
  frequencies, with the efficiency that gives the set's S-band gain; the EIRP density and the G/T
  of S band are carried over.
* The terminal in L band is the handheld and in Ku band the VSAT, the report naming a terminal for
  S band and Ka band only.
