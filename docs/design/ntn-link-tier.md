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
| The calibration | `calibration_cases`, `coupling_loss_samples`, `coupling_loss_statistics`, `ray_from_satellite`, `draw_terminal_in_cell` | TR 38.821 Table 6.1.1.1-9 (the thirty cases), Table 6.1.1.1-5 (the placing of the terminals: uniform over the Voronoi cell of each beam) and Table 6.1.1.1-6 (the boresight of the central beam) |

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
* A ray sent from the satellite in a direction of the UV plane meets the Earth at a slant range
  and an elevation. The elevation is had by the law of sines in the triangle of the satellite,
  the centre of the Earth and the place: `(R + h)·sin θ = R·cos ε`, with `θ` the angle off the
  nadir. It is 90° at the nadir and 0° at the horizon; the boresight `(0.107, 0)` of the
  geostationary orbit gives 44.9° for the report's target of 45°.
* The cell of a beam is its Voronoi cell in the lattice of beams: a hexagon about the boresight
  whose corners stand at `sin(HPBW/2)` from it, on the half-power contour, and at 30° from the
  directions of the six neighbouring beams. Every point of it is nearer to the beam's own centre
  than to any other's.
* The two functions that draw take a `DeterministicRng` of the platform; the same seed gives the
  same distribution twice.
* A table is read at the elevation nearest the one tabulated; a tie goes to the higher elevation,
  the smaller loss.

## The model against the figures of 3GPP

### What counts as checked

The pass of ADR-0015: for the S-band and Ka-band cases of TR 38.821 Table 6.1.1.1-9, the median
of the coupling loss within 2 dB of the 50 percent column of Table 6.1.1.2-1 (downlink).
The model's worst case is 0.52 dB from the report over the thirty cases (SC17); the uplink, set
beside Table 6.1.1.2-2 and not part of the pass, is within 0.32 dB (SC2). Each is held by
`tests/test_satellite/test_ntn_channel.py`, and the table below is read at that test's settings:
seed 2024, 40 terminals in each of the 19 beams.

| Case | Orbit, set, terminal, band | Downlink, report | Downlink, model | Δ median | Uplink, report | Uplink, model | Δ median |
| --- | --- | --- | --- | --- | --- | --- | --- |
| SC1 | GEO, Set 1, VSAT, Ka | 109.3 / 113.6 / 117.9 | 109.3 / 113.3 / 117.4 | −0.27 | 109.2 / 113.5 / 117.8 | 109.3 / 113.4 / 117.3 | −0.08 |
| SC2 | GEO, Set 1, VSAT, Ka | 109.2 / 113.6 / 118.0 | 109.1 / 113.1 / 117.2 | −0.46 | 109.2 / 113.5 / 117.8 | 108.8 / 113.2 / 117.7 | −0.32 |
| SC3 | GEO, Set 1, VSAT, Ka | 109.3 / 113.7 / 118.0 | 109.2 / 113.3 / 117.5 | −0.39 | 109.2 / 113.5 / 117.8 | 109.0 / 113.2 / 117.5 | −0.32 |
| SC4 | GEO, Set 1, handheld, S | 138.0 / 140.3 / 142.5 | 137.9 / 140.2 / 142.5 | −0.09 | 137.9 / 140.2 / 142.5 | 137.9 / 140.2 / 142.6 | +0.01 |
| SC5 | GEO, Set 1, handheld, S | 138.0 / 140.3 / 142.5 | 137.8 / 140.3 / 142.5 | +0.00 | 138.0 / 140.3 / 142.5 | 138.1 / 140.2 / 142.4 | −0.13 |
| SC6 | LEO-600, Set 1, VSAT, Ka | 96.2 / 97.5 / 98.9 | 96.0 / 97.2 / 98.5 | −0.28 | 96.1 / 97.4 / 98.8 | 96.0 / 97.2 / 98.6 | −0.21 |
| SC7 | LEO-600, Set 1, VSAT, Ka | 96.2 / 97.5 / 98.9 | 95.9 / 97.3 / 98.6 | −0.25 | 96.1 / 97.4 / 98.8 | 95.9 / 97.3 / 98.6 | −0.08 |
| SC8 | LEO-600, Set 1, VSAT, Ka | 96.2 / 97.5 / 98.9 | 96.0 / 97.3 / 98.7 | −0.25 | 96.1 / 97.4 / 98.8 | 95.9 / 97.2 / 98.6 | −0.16 |
| SC9 | LEO-600, Set 1, handheld, S | 123.7 / 125.3 / 127.0 | 123.7 / 125.3 / 127.0 | +0.01 | 123.7 / 125.3 / 127.1 | 123.8 / 125.4 / 127.1 | +0.05 |
| SC10 | LEO-600, Set 1, handheld, S | 123.7 / 125.3 / 127.0 | 123.7 / 125.3 / 127.0 | −0.01 | 123.7 / 125.4 / 127.1 | 123.6 / 125.4 / 127.1 | −0.01 |
| SC11 | LEO-1200, Set 1, VSAT, Ka | 102.2 / 103.5 / 105.0 | 101.9 / 103.3 / 104.7 | −0.24 | 102.2 / 103.4 / 104.8 | 102.0 / 103.3 / 104.6 | −0.09 |
| SC12 | LEO-1200, Set 1, VSAT, Ka | 102.2 / 103.5 / 105.0 | 101.9 / 103.2 / 104.6 | −0.31 | 102.2 / 103.4 / 104.8 | 101.9 / 103.3 / 104.7 | −0.12 |
| SC13 | LEO-1200, Set 1, VSAT, Ka | 102.2 / 103.5 / 105.0 | 102.0 / 103.3 / 104.7 | −0.24 | 102.2 / 103.4 / 104.8 | 102.0 / 103.2 / 104.7 | −0.16 |
| SC14 | LEO-1200, Set 1, handheld, S | 129.8 / 131.3 / 133.0 | 129.7 / 131.3 / 133.2 | +0.04 | 129.7 / 131.4 / 133.1 | 129.7 / 131.4 / 133.2 | +0.03 |
| SC15 | LEO-1200, Set 1, handheld, S | 129.8 / 131.4 / 133.0 | 129.7 / 131.3 / 133.0 | −0.11 | 129.7 / 131.4 / 133.1 | 129.7 / 131.3 / 133.0 | −0.11 |
| SC16 | GEO, Set 2, VSAT, Ka | 117.3 / 121.7 / 126.0 | 116.9 / 121.4 / 125.4 | −0.32 | 117.2 / 121.5 / 125.8 | 117.1 / 121.2 / 125.6 | −0.28 |
| SC17 | GEO, Set 2, VSAT, Ka | 117.3 / 121.7 / 126.0 | 116.8 / 121.2 / 125.6 | −0.52 | 117.2 / 121.5 / 125.8 | 117.1 / 121.2 / 125.5 | −0.32 |
| SC18 | GEO, Set 2, VSAT, Ka | 117.4 / 121.8 / 126.1 | 116.9 / 121.4 / 125.6 | −0.41 | 117.2 / 121.5 / 125.8 | 116.8 / 121.3 / 125.6 | −0.23 |
| SC19 | GEO, Set 2, handheld, S | 143.4 / 145.8 / 148.1 | 143.4 / 145.7 / 148.1 | −0.10 | 143.4 / 145.7 / 148.1 | 143.2 / 145.7 / 148.1 | +0.04 |
| SC20 | GEO, Set 2, handheld, S | 143.4 / 145.8 / 148.1 | 143.3 / 145.8 / 148.0 | −0.03 | 143.4 / 145.7 / 148.1 | 143.7 / 145.7 / 147.8 | +0.02 |
| SC21 | LEO-600, Set 2, VSAT, Ka | 100.3 / 105.5 / 111.1 | 99.7 / 105.3 / 110.6 | −0.20 | 100.1 / 105.4 / 111.0 | 99.3 / 105.1 / 111.1 | −0.28 |
| SC22 | LEO-600, Set 2, VSAT, Ka | 100.3 / 105.5 / 111.1 | 100.4 / 105.3 / 110.8 | −0.21 | 100.1 / 105.4 / 111.0 | 99.4 / 105.3 / 111.4 | −0.08 |
| SC23 | LEO-600, Set 2, VSAT, Ka | 100.4 / 105.6 / 111.1 | 99.9 / 105.4 / 110.8 | −0.24 | 100.1 / 105.4 / 111.0 | 100.1 / 105.3 / 111.1 | −0.10 |
| SC24 | LEO-600, Set 2, handheld, S | 129.8 / 131.5 / 133.3 | 129.8 / 131.6 / 133.4 | +0.07 | 129.8 / 131.5 / 133.4 | 129.9 / 131.5 / 133.3 | +0.02 |
| SC25 | LEO-600, Set 2, handheld, S | 129.8 / 131.5 / 133.3 | 129.8 / 131.5 / 133.3 | +0.02 | 129.8 / 131.6 / 133.4 | 129.8 / 131.4 / 133.4 | −0.15 |
| SC26 | LEO-1200, Set 2, VSAT, Ka | 106.1 / 111.6 / 117.3 | 106.1 / 111.1 / 116.7 | −0.50 | 106.0 / 111.4 / 117.1 | 105.5 / 111.3 / 116.8 | −0.12 |
| SC27 | LEO-1200, Set 2, VSAT, Ka | 106.1 / 111.6 / 117.2 | 106.0 / 111.1 / 117.6 | −0.51 | 106.0 / 111.4 / 117.1 | 105.6 / 111.1 / 116.6 | −0.29 |
| SC28 | LEO-1200, Set 2, VSAT, Ka | 106.2 / 111.6 / 117.3 | 106.5 / 111.2 / 116.4 | −0.38 | 106.0 / 111.4 / 117.1 | 105.8 / 111.3 / 117.3 | −0.09 |
| SC29 | LEO-1200, Set 2, handheld, S | 135.8 / 137.6 / 139.4 | 135.7 / 137.5 / 139.4 | −0.12 | 135.8 / 137.6 / 139.5 | 135.7 / 137.5 / 139.4 | −0.10 |
| SC30 | LEO-1200, Set 2, handheld, S | 135.8 / 137.6 / 139.4 | 135.8 / 137.6 / 139.4 | −0.04 | 135.8 / 137.6 / 139.5 | 135.9 / 137.6 / 139.4 | −0.02 |

Each figure is the loss at 5 / 50 / 95 percent of the terminals, in dB; Δ median is the model's
median less the report's. The model's columns come from 40 terminals in each of the 19 beams
(760 in all), placed uniformly over the cell of their beam, in line of sight under a clear sky,
with the shadowing of a rural link drawn at each terminal's own elevation and the gases of the
atmosphere at it. With so few terminals the figures move from one seed to the next: over five
other seeds the 5 and 95 percent figures of a case move by up to about 1 dB and its median by up
to 0.4 dB.

### The 5 and 95 percent columns

All ninety figures of Tables 6.1.1.2-1 and 6.1.1.2-2 — 5, 50 and 95 percent, on the downlink and
on the uplink, over the thirty cases — stand within 0.9 dB of the model's at the settings above:
19 of the 30 cases within 0.5 dB at every percentile, 26 within 0.6 dB. Every case beyond has a
VSAT in Ka band, as have the widest spreads of the report — 8.6 dB or more between the 5 and the
95 percent figure — and their gaps are at 5 and 95 percent.

The six cases with the narrowest beams — SC6, SC7 and SC8 at 600 km and SC11, SC12 and SC13 at
1,200 km, Set 1 with a VSAT in Ka band — are the ones to look at, because there the shadowing is
read at the edge of a row of TR 38.811 Table 6.6.2-3: 3.6 dB at 80° of elevation against 0.4 dB at
90°, the two rows meeting at 85°. Every terminal of their 19 cells stands above 85° — between
about 85.4° (the corner of the farthest cell at 1,200 km) and 90° — so all of them read the row of
0.4 dB, and the model's spread is the report's: for SC6 it gives 96.0 / 97.2 / 98.5 dB where the
report prints 96.2 / 97.5 / 98.9, and for SC11 101.9 / 103.3 / 104.7 against 102.2 / 103.5 /
105.0. A test holds the six cases within 0.4 dB of the three printed figures, in both directions.

An earlier reading of these cases, which put the terminals of the outer beams near 83° and had
their loss spread by more than 5 dB, came from an elevation that `ray_from_satellite` computed
wrongly for every direction off the nadir, and is withdrawn: the report needs no unstated
assumption for these six cases. The wider beams of Set 2 in the same orbits (SC21 to SC23 and SC26
to SC28) do reach below 85°, and the report's wider spread for them is reproduced as well.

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
