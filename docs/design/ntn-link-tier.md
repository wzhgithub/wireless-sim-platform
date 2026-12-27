# The tier of links: the channel, the antenna, the link budget and the adjudication of a packet

This note records what the tier of links holds (N3a, N3b and N3c-b1; Q17, Q18, Q28, Q30, Q31, Q35,
Q49 and Q51 of `redesign-deploy-ntn-grill.md`; ADR-0015), where each figure comes from, and how the
model stands against the figures 3GPP prints. The first half is `wsim/engine_ref/ntn_channel.py`, a
module of pure functions beside `wsim/engine_ref/orbits.py`; nothing in it judges a packet. The
second half — the delay and the Doppler in the adjudication of a packet, the transparent payload as
one path, the channel of the report read by the engine — is `wsim/engine_ref/ntn_link.py` with the
changes it makes in `mac.py`, `channel.py`, `interference.py` and `world.py`, and is described in the
last section, which ends with the first experiment as it runs with its traffic and with the second,
the park's terminals by satellite alone and by the park's own stations. The policy of handover is
built after it.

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
assumption marked so. A `Constellation` names its antenna — `antenna_parameter_set`, read at
`antenna_orbit` or at the orbit of TR 38.821 nearest each shell's altitude, and `beam_count` — and
the engine reads it twice, alike: `wsim/engine_ref/beams.py` lays the beams out for the geometry
(the grants, the service and the view a policy reads), and `wsim/engine_ref/ntn_link.py` reads the
same layout for the channel of a packet, so the beams that judge a packet are the beams that say
where a grant goes. The four presets name Set 1 at their own altitudes and 19 beams. The switches
of the channel model — the environment, the rain rate, the scintillations — are the parameters of
`prop.ntn_38_811.v1`.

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

The whole comparison is held in one place, `tests/test_satellite/test_comparison_with_3gpp.py`,
which anyone can run with one command and which names, in whatever fails, the table, the orbit,
the quantity, the model's figure, the report's and the gap between them:

```sh
uv run pytest tests/test_satellite/test_comparison_with_3gpp.py -q
```

It covers both halves of the pass of ADR-0015: the delay and the round trips (below) and the median
of the coupling loss (next). Every figure stands within 0.07 percent of the report's, where the
tolerance is 1 percent, and every median within 0.52 dB, where the tolerance is 2 dB.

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

### The delay and the round trips

The delay is not read off the mathematics of orbits but from runs of the engine. For each of the
five orbits the reports tabulate, the comparison places two terminals, three gateways and one
satellite on the sphere where the reports put them — a terminal at 10° and at 90° of elevation,
a gateway at 5° (TR 38.811, clause 5.3) and at 10° (TR 38.821) — sends one packet each way over the
`Transparent Payload` on three paths, and reads what the run traced: the `satellite_geometry` of
each terminal on the ground (its slant range and the one-way delay of its link) and the
`signal_arrived` event of each packet, whose delay is the sum of the two legs of its path as the
engine judged it. A gateway is a `Feeder Station`, joined to the satellite by its `Feeder Link`, and
the engine observes none: beside each gateway stands a terminal at its place, which traces the
geometry of the gateway's link, and a test holds that the gateway's own leg in a packet's path is
that geometry.

TR 38.811, clause 5.3: Table 5.3.2.1-1 for the geostationary orbit and Table
5.3.4.1-1 for the low orbits at 600 km and 1,500 km and the medium orbit at 10,000 km.
A bent-pipe satellite's one-way delay is over the path gateway–satellite–terminal with the gateway
at 5° and the terminal at 10°, and its round trip is twice that; a regenerative satellite's is the
service link alone.

| Orbit | Path | Distance, report (km) | Distance, model (km) | Delay, report (ms) | Delay, model (ms) | Gap in delay |
| --- | --- | --- | --- | --- | --- | --- |
| GEO, 35,786 km | satellite – terminal at 10° | 40,586 | 40,581.2 | 135.286 | 135.364 | +0.058 % |
| GEO, 35,786 km | satellite – gateway at 5° | 41,126.6 | 41,121.2 | 137.088 | 137.166 | +0.057 % |
| GEO, 35,786 km | satellite – terminal at the zenith | 35,786 | 35,786.0 | 119.286 | 119.369 | +0.070 % |
| GEO, 35,786 km | bent pipe, one way | 81,712.6 | — | 272.375 | 272.530 | +0.057 % |
| GEO, 35,786 km | bent pipe, round trip | 163,425.3 | — | 544.751 | 545.060 | +0.057 % |
| GEO, 35,786 km | regenerative, one way | 40,586 | — | 135.286 | 135.364 | +0.058 % |
| GEO, 35,786 km | regenerative, round trip | 81,172.0 | — | 270.572 | 270.728 | +0.058 % |
| LEO, 600 km | satellite – terminal at 10° | 1,932.24 | 1,931.6 | 6.440 | 6.443 | +0.050 % |
| LEO, 600 km | satellite – gateway at 5° | 2,329.01 | 2,328.0 | 7.763 | 7.766 | +0.033 % |
| LEO, 600 km | satellite – terminal at the zenith | 600 | 600.0 | 2.000 | 2.001 | +0.069 % |
| LEO, 600 km | bent pipe, one way | 4,261.2 | — | 14.204 | 14.209 | +0.034 % |
| LEO, 600 km | bent pipe, round trip | 8,522.5 | — | 28.408 | 28.418 | +0.034 % |
| LEO, 600 km | regenerative, one way | 1,932.24 | — | 6.44 | 6.443 | +0.050 % |
| LEO, 600 km | regenerative, round trip | 3,864.48 | — | 12.88 | 12.886 | +0.050 % |
| LEO, 1,500 km | satellite – terminal at 10° | 3,647.5 | 3,646.3 | 12.158 | 12.163 | +0.038 % |
| LEO, 1,500 km | satellite – gateway at 5° | 4,101.6 | 4,100.0 | 13.672 | 13.676 | +0.030 % |
| LEO, 1,500 km | satellite – terminal at the zenith | 1,500 | 1,500.0 | 5.000 | 5.003 | +0.069 % |
| LEO, 1,500 km | bent pipe, one way | 7,749.2 | — | 25.83 | 25.839 | +0.034 % |
| LEO, 1,500 km | bent pipe, round trip | 15,498.4 | — | 51.661 | 51.677 | +0.032 % |
| LEO, 1,500 km | regenerative, one way | 3,647.5 | — | 12.16 | 12.163 | +0.021 % |
| LEO, 1,500 km | regenerative, round trip | 7,295.0 | — | 24.32 | 24.325 | +0.021 % |
| MEO, 10,000 km | satellite – terminal at 10° | 14,018.16 | 14,014.7 | 46.727 | 46.748 | +0.045 % |
| MEO, 10,000 km | satellite – gateway at 5° | 14,539.4 | 14,535.4 | 48.464 | 48.485 | +0.043 % |
| MEO, 10,000 km | satellite – terminal at the zenith | 10,000 | 10,000.0 | 33.333 | 33.356 | +0.070 % |
| MEO, 10,000 km | bent pipe, one way | 28,557.6 | — | 95.192 | 95.233 | +0.043 % |
| MEO, 10,000 km | bent pipe, round trip | 57,115.2 | — | 190.38 | 190.466 | +0.045 % |
| MEO, 10,000 km | regenerative, one way | 14,018.16 | — | 46.73 | 46.748 | +0.038 % |
| MEO, 10,000 km | regenerative, round trip | 28,036.32 | — | 93.45 | 93.496 | +0.049 % |

TR 38.821, Table 4.2-2 and Table 7.1-1: both links at the minimum elevation of 10°, then both at
the zenith. These are the round trips of the pass.

| Orbit | Quantity | Report | Model | Gap |
| --- | --- | --- | --- | --- |
| GEO, 35,786 km | greatest distance to a terminal | 40,581 km | 40,581.2 km | +0.000 % |
| GEO, 35,786 km | transparent payload, greatest round trip | 541.46 ms | 541.457 ms | −0.001 % |
| GEO, 35,786 km | transparent payload, least round trip | 477.48 ms | 477.477 ms | −0.001 % |
| LEO, 600 km | greatest distance to a terminal | 1,932 km | 1,931.6 km | −0.019 % |
| LEO, 600 km | transparent payload, greatest round trip | 25.77 ms | 25.773 ms | +0.012 % |
| LEO, 600 km | transparent payload, least round trip | 8 ms | 8.005 ms | +0.067 % |
| LEO, 1,200 km | greatest distance to a terminal | 3,131 km | 3,130.9 km | −0.002 % |
| LEO, 1,200 km | transparent payload, greatest round trip | 41.77 ms | 41.775 ms | +0.011 % |

What is reproduced and what is not: every figure above is reproduced within the tolerance, and
none needs a caveat on the model's side. The gaps are not zero, and each has its cause in what the
reports assumed, held by a test so that the cause is checked and not merely asserted:

* **The speed of light of TR 38.811.** Every delay the tables of its clause 5.3 print is the
  distance printed beside it over a speed of light rounded to 300,000 km a second — 119.286 ms for
  35,786 km, 2 ms for 600 km — where TR 38.821 names 299,792,458 m/s (Note 4 of Table 4.2-2) and
  the model uses that value. At the same distance the model's delay is therefore 0.069 percent the
  longer, which is the whole of the gap at the zenith.
* **The Earth of TR 38.811's tables.** The same tables were computed on a sphere of 6,378 km: their
  distances agree with that radius to 0.1 km. Clause 6.6.2 of the report, TR 38.821 and the model
  take 6,371 km, so the model's distance to a place at 10° or 5° is up to 0.04 percent the shorter,
  which sets against the first cause and leaves +0.05 percent at 10° and +0.03 percent at 5°.
* **The rounding of TR 38.821.** For the orbit at 1,200 km it prints a greatest round trip of
  41.77 ms, where four times the distance it prints in the same table (3,131 km) over the speed of
  light it names gives 41.78 ms: the report's figure lies 0.01 percent below its own distance, and
  the model's lies 0.01 percent above the figure. The least round trip at 600 km is printed as the
  round figure 8 ms, where four legs of 600 km give 8.005 ms.

The regenerative figures are set beside the delay of the service link, which is what they are by
the report's definition. The engine builds no `Regenerative Payload` yet (N5), so nothing of a
payload is checked by them, and they are not part of the pass.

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

## The second half: how a packet is judged in a scenario with satellites

Everything below is in the engine only when a scenario names a `Constellation` (`constellation_ref`
resolved to a document on the `BuildPlan`). A scenario that names none keeps the engine's present
behaviour byte for byte: `tests/test_satellite/test_a_terrestrial_scenario_is_unchanged.py` holds
six terrestrial runs — TDMA, CSMA, the heterogeneous network of GC-1, the co-channel victim with a
jammer, a two-cell handover, a link under Control Knob commits of every boundary — to the canonical
digest of their metrics, records and events.

### The delay of propagation

A transmission `tx` carries a delay `delay_s`: the range between its two ends at the departure over
the speed of light, summed over the legs of a `Transparent Payload`. Its reception begins at
`arrival_s = start_s + delay_s` and ends at `arrival_end_s = end_s + delay_s`. Three events of the
heap carry it: `tx_end` at the end of the airtime (as before), `rx_begin` at the arrival and
`rx_end` at the end of the reception. Priorities inside one instant are: state changes (0),
completions (1), the arrival of a signal (2), starts (3), traffic (4) — the arrival is judged after
every completion of its instant and before every start, so a transmitter that stops at the instant
of arrival does not block it, and a reception that ends at an instant releases its interface before
the next transmission begins there.

* `rx_begin` decides the rule of half duplex at that instant — an interface transmitting now
  receives nothing (`HALF_DUPLEX_BLOCKED`), one free now receives — unless its node has left
  service while the signal travelled, which has already failed the reception with `NODE_FAILED`. A
  `signal_arrived` event is traced, with the delay.
* `rx_end` runs the Unified Per-Packet Adjudication Chain with the wanted channel read at the
  departure and kept on the reception, so that a Control Knob committed while the signal travelled
  — at the end of the airtime, when the sender became idle — changes nothing the packet was sent
  with. The record is dated by the arrival; the ARQ retransmission is queued then, and a Control
  Knob waiting for the receiver's next transmission takes effect when the reception ends.
* The interferers are dated by their own arrivals: an interferer's interval at a receiver begins
  when what it radiates has travelled the range between the two and ends a delay after it stops,
  and it is registered only if it arrives while the reception lasts. An interferer whose radiation
  is over before the wanted signal arrives is not heard; one that starts after the signal has left
  the sender and arrives before it has passed is. So is one that has left the air before the signal
  left the sender and is still arriving when the signal comes: a reception that begins takes the
  transmissions on the air and those kept in `world.travelling`, and the interval of one that has
  already stopped is closed where its radiation has passed. What reaches the receiver decides, not
  when it left its source (`test_a_talker_in_the_slot_before_is_judged_as_one_on_the_air_with_the_wanted_signal`).
* The carrier sense of a CSMA Radio Interface (`interference.channel_busy`) is on the same
  clock: a terminal that listens before it sends hears what has arrived at it. A transmission
  is heard at an interface from the instant its signal arrives there until a delay after its
  source stops radiating it — the end of its airtime or the instant it was cut short — and not
  before it arrives. So a transmission that has left the air is kept (`world.travelling`, by
  its source) while its radiation may still be travelling, which is at most the delay of the
  farthest two Radio Interfaces of the world, for the carrier sense and for the receptions that
  begin meanwhile; the checkpoint writes what is kept. The random
  access of a satellite link — its timing by the round trip — is the timing of the radio
  interface, a later milestone.
* A transmission cut short — its node leaving service — is recorded where it is cut, as before;
  its arrival, if it had not happened, judges nothing.

### The channel of TR 38.811 as the engine reads it

`prop.ntn_38_811.v1` is the environment's propagation model (`channel.py` reads it through
`ntn_link.NtnLinks`). Its parameters are `environment` (one of the four scenarios of TR 38.811
Table 6.6.1-1; suburban by default), `rain_rate_mm_h` (0: clear sky), `scintillation` (off), and
the three `terrestrial_*` parameters of the log-distance model that a link between two nodes on
the ground keeps. A link with a satellite at one end takes, at each instant:

* **The loss** (`loss_db`): `basic_path_loss_db` at the slant range and the transmitter's
  frequency, with the clutter loss when the link is out of line of sight and one value of the
  shadow fading; the gases (`atmospheric_gas_attenuation_db`); the rain when the rain rate is set,
  above 6 GHz and from 5 degrees of elevation; the ionospheric scintillation below 6 GHz or the
  tropospheric one above, when switched on. The state of line of sight and the shadow fading are
  drawn per link — keyed by the pair of nodes, in whichever direction the link is asked for — from
  two streams of the run's seed: one uniform draw, compared with the probability of Table 6.6.1-1
  at the elevation of the instant, so that a link turns to line of sight as its satellite rises;
  and one unit-normal draw, scaled by the deviation the report gives for the elevation and the
  state. The coupling of interference reads the same link without its shadowing
  (`coupling_loss_db`): the free space loss and the gases.
* **The gain of the satellite** (`satellite_gain_db`): the beam of the satellite whose boresight
  is nearest to the ground node, at the node's angle off that boresight, by `beam_gain_db` — the
  greatest gain of the set on transmit (`tx_max_gain_db`) or on receive (`rx_max_gain_db`) and the
  set's 3 dB beamwidth. The boresights are `beam_boresights` for the satellite's altitude and the
  band the constellation names on that link — the service band on a `Service Link`, the feeder
  band on a `Feeder Link` — laid out about the nadir in the frame whose axis is the satellite's
  velocity and whose plane is perpendicular to its radius. The ground node's own antenna stays the
  one the scenario mounts.
* **Service**: a satellite serves a node on the ground while the node sees it at or above the
  constellation's `min_elevation_deg`, with the Earth not between them, and while it stands inside
  the half-power contour of one of the beams. Outside the pattern the loss is infinite and the pair
  is no more a candidate of the coupling than two nodes with no band in common.

A traced loss is still the authority where there is one — it is written over the model's in the
coupling snapshot — and a receiver under `MEASURED_LOSS_TRACE` or `MEASURED_SINR_TRACE` is given
nothing of the model, as for any link. The `wanted_power_matrix` of the neighbour measurements
still reads the scenario's antennas: a transparent satellite is not a base station and nothing
measures it.

### The Transparent Payload as one path

A `Satellite Node` of a constellation whose `payload` is `transparent` forwards a packet without
judging it (`mac.departure_of`). When a packet's `Logical Link` leads into one, the engine resolves
the second link at the departure — the route from the satellite to the packet's destination, which
may pass through the satellite because a route is allowed to — and the packet goes on the air once,
received at the ground node at the end of the second link. The record names that node as its
destination, the `packet_adjudicated` event is traced there, and the delay is the sum of the two
legs'. The attempt is refused before the air, with the code a record may carry for it, when:

* the satellite has no route to the destination (`NO_ROUTE`, `LINK_OUTAGE`, `NODE_FAILED`,
  `UNREGISTERED`, as the route says), or the second link leads into another satellite
  (`NO_ROUTE`: a chain through two satellites is not one radio path);
* the satellite has no `Feeder Station` of the constellation in its sight (`LINK_OUTAGE`) — a
  satellite stands at or above the minimum elevation as the station sees it;
* the satellite does not serve the ground node at either end of the path (`LINK_OUTAGE`).

A flow that ends at a transparent satellite is `NO_ROUTE`: the satellite carries no `Base Station`.

The wanted channel of the path (`NtnLinks.path_channel`) is read once, at the ground end:

* **The signal** is the satellite's transmission on the second link as the receiver gets it: the
  power of the satellite's Radio Interface on that link, at the gain of its beam towards the
  receiver, less the loss of that link at the interface's frequency, at the gain of the receiver's
  antenna. This is the transponder's output, and the scenario sets it with that interface's
  `tx_power_dbm`; the transponder's own gain is not a figure of the model.
* **The noise** is the receiver's thermal noise added to the noise the first link carried into the
  satellite, forwarded with the signal. The first link's carrier-to-noise ratio at the satellite is
  the budget of TR 38.821 with the satellite named by its G/T: the transmitter's power and antenna
  gain, the share of its band the satellite accepts, the loss of the link, and the satellite's
  G/T on that link over the transmitter's bandwidth. The forwarded noise is the signal less that
  ratio.

So the path is only as clean as its first link, and a terminal that closes the uplink over a
narrow band is heard at the gateway: the handheld of TR 38.821 is budgeted over 360 kHz, and over
20 MHz its uplink does not close. The two examples of the line say what they assume.

### The first experiment, as run: the curve of throughput against time

`scenarios_examples/leo_single_pass.yaml` is the first of the four experiments (ADR-0015; Q35): one
terminal at the park and one pass of a satellite of the Starlink shell at 550 km, from its rise to
its setting. Since N3c-b1 the terminal also sends traffic to a gateway at the park through the
satellite — 10 packets a second each way, 128 bytes each, over the whole pass — and the run archives
what became of it second by second as its delivery curve (`wsim.runtime.delivery_curve.py`: the
packets offered, delivered and lost in each second, the share lost, the bytes delivered and the
throughput they make, and the mean delay of the delivered packets from generation to arrival; a
packet counts in the second in which it was generated). The rows add up to the run's own summary,
and `scenarios_examples/results/leo_single_pass_delivery_curve.csv` is the curve of the run as a
document.

The satellite the experiment follows is plane 20, satellite 19 of the first shell, which rises over
the park at about 1,151 s, passes closest at about 1,398.8 s — 89.6° of elevation, 4 km beside the
zenith — and sets at about 1,647 s. The curves of elevation, slant range, one-way delay and `Carrier
Doppler Shift` are where the geometry puts them, as before. The curve of throughput is this:

| Second | Packets offered | Delivered | Lost | Share lost | Throughput | Mean delay |
| --- | --- | --- | --- | --- | --- | --- |
| 1396 | 20 | 4 | 16 | 0.80 | 4,096 bit/s | 7.386 ms |
| 1397 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.386 ms |
| 1398 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.385 ms |
| 1399 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.385 ms |
| 1400 | 20 | 20 | 0 | 0.00 | 20,480 bit/s | 7.386 ms |

In every other second from 1,150 s to 1,649 s all 20 packets offered are refused with
`LINK_OUTAGE` before the air. Over the run, 84 of 10,000 packets are delivered (0.84 percent); the
mean delay of those, 7.386 ms, is the two legs over the satellite — 3.67 ms at the closest approach
— with the airtime of the packet and, for the gateway's packets, the wait for its slot besides;
their mean SINR is 21.3 dB. The run was given a budget of 60 s of wall time and 1 GB of memory and
takes, on the engine as it stands after the two parts of the satellite line were reconciled, three
times 10.4 to 10.6 s and 636 to 647 MB. Its curve is what it was before the reconciliation, digest
for digest. Of the growth against the 9.7 to 9.9 s and 529 to 553 MB measured before it, the most is
the runner's import of PyTorch, which names the host's GPU in the manifest (ADR-0016): about 170 MB
and 0.4 s before the run starts. The reconciliation itself takes about 70 MB back, the gateway being
no longer observed, and adds about 0.4 s to the run; `scenarios_examples/README.md` says what was
measured.

What the curve shows is the assumption recorded below, made visible: the pattern of the satellite's
nineteen beams lies about the nadir and moves with the satellite, and in Ku band at 550 km it is some
35 km across, crossing the park at 7 km a second. The park is therefore served for about four seconds
around the closest approach of the pass and at no other instant of it, however high the satellite
stands, and the curve of throughput against elevation is a spike of five seconds in a pass of eight
minutes. The satellite the experiment followed until N3c-b1 — plane 66, satellite 5, which reaches
88° at about 943 s — passes 20 km beside the zenith, outside the pattern, and would have delivered
nothing; the experiment was moved to the pass that crosses nearest the zenith so that the curve
shows the seconds of service at all. The model was not changed to produce the curve. What would
change it is the steering of the pattern over a terminal, which is the work on beams, and the
second experiment shows what the pattern as it stands does to a whole park.

### The second experiment, as run: the park by satellite alone and by its stations

The second experiment (ADR-0015; Q35; the conventions of the record's fourth and fifth rounds) puts
the park's terminals under the first shell of Starlink, `shell-550-53`, and sets two cases beside
each other: the park with its five stations taken out, every terminal reaching the network by
satellite alone under the policy of handover, and the park served by its stations as on the ground,
the satellites declared as well. The park is the one the appearance line rebuilt — its terminals
walk and drive on their routes, its stations grant the uplink, its policy hands a terminal from
station to station and every station hands what it receives to a core gateway — and the traffic of
every terminal ends at that core in both cases: in the main case the `Feeder Station` hands it on
over a backhaul like a station's. The documents are `scenarios_examples/leo_park/
leo_park_by_satellite.yaml` and `leo_park_by_stations.yaml`, written from the park's own builder;
`scenarios_examples/README.md` says what each assumes, what stays of what the rebuild added, the
budget and what was measured. What bears on the figures is this.

With the phases the preset gives the shell at the start of the simulation, the beams of two of its
1,584 satellites pass over the park in 2,260 s: plane 20, satellite 19 — the satellite of the first
experiment — holds the park's terminals from about 1,396.7 s to 1,401.0 s, and plane 67, satellite 0
from about 2,248.6 s to 2,251.1 s. The park's terminals move within less than a kilometre of one
another, which the pattern crosses in a quarter of a second, so a passage holds them all within a
second of one another.
The run lasts as long as it does so that a terminal lives through both passages and changes
satellite once. Each case keeps 22 of the park's 200 terminals, one in ten of each kind, to keep
within a budget of 20 minutes and 8 GB a case, the budget the experiment was first given; with the
25 it kept before, the main case would end at about 7.6 GB on the rebuilt park, within the budget
by less than a twentieth. On the engine of this branch the main case took 434 s and 7.11 GB and the
control 365 s and 4.70 GB, with seed 42, on the Apple M4 Max the first experiment was measured on
and with nothing else of the platform running; on the engine before the timing of the radio
interface joined the satellite line the same two documents took 462 s and 6.78 GB and 398 s and
4.57 GB.

| Measure | By satellite alone | By the park's stations | Before the rebuild, by satellite | Before, by the stations |
| --- | --- | --- | --- | --- |
| Run | `run-717b044ee0936af7421eb57645ec5023` | `run-2cbd8ca35f5c64cbbd5f389024d3983e` | `run-e59a4bfe03b10ac45b7a53200519c6d7` | `run-175b8f61fba24d6b6c3d369f98dff569` |
| Terminals | 22 | 22 | 25 | 25 |
| Mean share of time with service | 0.0029 | 1.0000 | 0.0029 | 1.0000 |
| Mean seconds without service, a terminal | 2,253.5 s | 0.0 s | 2,253.6 s | 0.0 s |
| Changes of satellite, a terminal | 1.00 | 0.00 | 1.00 | 0.00 |
| Changes of beam, a terminal | 5.95 | 0.00 | 6.00 | 0.00 |
| Changes of station, a terminal | 0.00 | 15.18 | 0.00 | 0.00 |
| Throughput delivered, the park | 109 bit/s | 40,021 bit/s | 65 bit/s | 21,617 bit/s |
| Delay of a delivered packet | 35.98 ms | 4.51 ms | 135.89 ms | 153.29 ms |
| Share of packets lost | 0.9973 | 0.0002 | 0.9970 | 0.00003 |
| Packets offered / delivered | 176,692 / 479 | 176,692 / 176,655 | 95,423 / 288 | 95,423 / 95,420 |

The figures are computed from the runs' records and traces by `scenarios_examples/leo_park/
measures.py`, and kept as a document in `scenarios_examples/results/leo_park_measures.csv`; the
run ids are those the platform derives from each document alone with the engine of this branch. The
two columns on the right are the same experiment on the park before it was rebuilt, whose
terminals stood still and whose access was a frame of 0.2 s. What they say:

* **Serving by satellite alone costs nearly all the service, and the pattern of the beams is
  why.** A terminal is held by a satellite's beams for 6.3 to 6.7 s of the 2,260 s — the two
  passages — and by none for the rest, while the stations serve it throughout. The pattern of
  nineteen beams of Set 1 is 34 km across in Ku band and crosses the park at 7 km a second; a
  satellite serves the park only while its ground track passes within 17 km of it, which two
  satellites of the shell do in 2,260 s. Of the 176,692 packets offered — twice the number before,
  for the park's traffic within capacity is twice what it was first given — the 479 delivered are
  about all of those offered during the seconds of service; the others are refused before the air
  with `LINK_OUTAGE`. The channel and the policy were not changed to produce these figures: every
  packet that went on the air while a beam held its terminal was delivered. That the terminals now
  walk and drive changes none of this by a tenth of a second. The record was first written from
  runs of the engine before the timing of the radio interface joined the satellite line and counted
  514 delivered. The 35 are the engine's: that engine read the beams that judge a packet in a
  frame mirrored against the one the geometry reads them in ("One correction on the way"), and put
  on the air packets offered at the edge of the pattern; this engine refuses them before the air.
* **It costs the handovers, kept apart.** Every terminal changes satellite once, at 2,248.6 s to
  2,248.8 s, by the policy's rule for a satellite that no longer reaches a terminal, and beam four
  times under `sat-1` — for one terminal, from beam 16 to 4, 6, 5 and 17 — and once or twice under
  `sat-2`: 5.95 to a terminal, where the terminals stood still for 6.00, one pedestrian leaving the
  shorter second passage a beam earlier. On the ground the rebuilt park hands its terminals from
  station to station as they move, 15.18 times each on average — a camera never, a pedestrian up
  to 15 times and a vehicle 33 to 81 — where before they stood still and changed none; and 37 of
  its packets fail on the air at the edges of cells, four attempts each, where before 3 were lost.
  The stations refuse none before the air, so service on the ground is still the whole run.
* **It costs delay, and the frame of the VSAT is why.** Before the rebuild the delay of a delivered
  packet was the park's access frame in both cases, 0.2 s to a terminal's slot. The park's access
  is now a grant: its stations grant the uplink in slots of 5 ms and hand each packet to the core
  in a backhaul slot of 0.72 ms, so the control's mean delay is 4.51 ms, against 153.29 ms. The
  park's granted uplink cannot be carried over to the satellite — a terminal that waits for a grant
  can wait only on a station, and the compiler refuses a link from it to a satellite — and a
  terminal that took blocks from the beam holding it would keep everything offered while no beam
  did; so the VSAT sends in a transmit slot of its own, in a frame of 50 ms. By satellite a packet
  waits for that slot, is 0.7 ms on the air, travels the two legs — 3.7 ms together near the
  zenith — and rides the same backhaul from the Feeder Station to the core: the mean is 35.98 ms,
  against 135.89 ms before, when the VSAT shared the park's frame. The main case's delay is now
  eight times the control's, and 3.7 ms of the difference is the satellite path; the rest is the
  VSAT's frame, an assumption of the experiment and not a finding about a satellite network.

What the experiment does not measure: the other shells of the constellation, by the convention of
the record's fourth round; and the whole park's 200 terminals, for the budget — with all of them the
main case would take about 70 minutes and some 60 GB.

### The Regenerative Payload and the Inter-Satellite Links, as built

Everything below is in the engine for a constellation whose `payload` is `regenerative` alone
(`wsim/engine_ref/inter_satellite.py`, with the links read in `ntn_link.py` and the coupling in
`satellites.py`); a scenario on the ground or over a `Transparent Payload` gives the results and
the run ids it gave, which the tests hold to the digests. The contracts gained the links of a
constellation (`inter_satellite_links`: the pattern, the band, the range limit and the antenna
gain, each with a default), the cadence of the rule on a scenario (`satellite_routing_interval_s`)
and the payload on a run's manifest (`satellite_payload`) by addition; a document that names none
of them writes no word of them.

**The payload.** A `Satellite Node` of a regenerative constellation carries the `Base Station` on
board. It is the end of the `Service Link` for what the stack does there: a packet sent up to it is
judged once, where it arrives, over the service link and its channel — the beam's gain, the loss of
TR 38.811 — and the satellite hands the packet on to its next leg, where it is judged again. Each
leg is a hop with a record of its own and carries its own delay of propagation, so the delay of
the path is the sum of the legs'. A flow may end at the satellite. The `Feeder Link` of a
regenerative satellite is a radio of its own: the power and the antenna the scenario mounts on its
`feeder` interface, the free space loss and the gases of TR 38.811, and the station at or above
the minimum elevation in the satellite's sight — not inside its beams, which serve the ground and
are a few tens of kilometres across. A `Transparent Payload` keeps its rule: its feeder
transmission is the transponder's output, radiated through the beams, and it stands only while the
station stands in one of them.

**The links.** The scenario declares each `Inter-Satellite Link` as a `Logical Link` of the role
`inter_satellite`, between the `isl` interfaces of two satellites, in both directions; the compiler
refuses a link under a transparent payload and a link between two satellites that are not
neighbours in the grid the owner chose (Q44) — next to one another in one plane of one shell, round
the plane, or at one place in two planes that stand next to one another. The engine decides
whether a link stands: only while the two satellites see each other, the Earth not between them,
and lie within the constellation's `range_limit_km` (5,000 km by default); it is asked at each
departure over it. The link is ideal, by the convention of the record's fourth round: no fading,
the delay of its range, and the free space loss of TR 38.811 at the frequency of the interface that
transmits, between two antennas of `antenna_gain_db` (40 dBi by default) that the constellation
gives the link, pointed at its other end. Both numbers are assumptions: the links in service are
believed to be optical, and neither their range nor their antennas are public. The links enter the
`Interference Coupling` as the service links do — cut by sight and by band, and never by the graph
of `Logical Link` s (ADR-0004): two satellites that do not see each other are no pair; two that do
are judged by the pruning rules with the antennas the scenario mounts, save that a satellite hears
the peer its link joins through the antenna the constellation gives it. A constellation that
declares no link keeps its satellites out of one another's coupling, as before.

**The rule of routing.** It is the constellation's and never a `Control Policy Plugin`'s (Q45).
From the ephemerides alone, each satellite's next hop towards each `Feeder Station` is the first
link of the best path over the grid at that instant:

* the path with the **fewest hops** over the `Inter-Satellite Link` s;
* among those of equal count, the one of **least delay**, the sum of its legs' delays, the last leg
  being a `Feeder Link` the scenario declares from a satellite at which the station stands in
  sight;
* among those still equal, the one whose **identifiers** along the path come first — so the same
  ephemerides give the same route whatever order the nodes were declared in.

A satellite that reaches no station, directly or over the grid, carries nothing for its terminals:
the attempt is refused with `LINK_OUTAGE` before the air, as a transparent satellite without a
station in sight refuses it. The rule is read again at a cadence the scenario names
(`satellite_routing_interval_s`, a second by default) and not at every slot; between two readings
a link that has fallen is refused at the departure over it, and the table takes the other way at
the next reading — a link cut by a fault is shown to do so in
`tests/test_satellite/test_satellite_routing.py`. The table is the rule read at an instant, so it
is state of the run alone; a run resumed from a checkpoint reads it again where the checkpoint
stood, and traces what a run never interrupted traces. A terminal's view carries, for each
satellite it is linked to, the hops and the delay of its route (`satellite_feeder_hops` and
`satellite_route_delay_s`), and each reading of the rule is traced as a `satellite_route` event a
satellite. A packet the other way — from a station to a terminal — takes the engine's route over
the links the scenario declares, the regenerative satellites forwarding, as any relay's; the rule
as the owner stated it is from each satellite to each station.

### The fourth experiment, as run: the park over the two payloads

The fourth experiment (ADR-0015, "Three milestones and four experiments"; Q28, Q29, Q44, Q45; the
convention of the record's fifth round) is the second experiment's main case — the park's terminals
by satellite alone on the rebuilt park, their traffic to the park's one `Feeder Station` and by it
to the core, the policy of handover bound, the run of 2,260 s — over the two payloads, and with the
station fed in two ways, so that the comparison is fair in both directions. The documents are
`scenarios_examples/leo_regen/{transparent,regenerative}_{direct,relay}.yaml`, written from the
second experiment's builder by `scenarios_examples/leo_regen/build.py`; `README.md` beside it says
what each assumes, the budget and what was measured. What bears on the figures is this.

* **The payload.** Over the `Transparent Payload` (`starlink-gen1@1.0.0`) the satellite serving the
  park only amplifies and forwards: a terminal's packet is judged once, at the station, and only
  while the satellite has the station in its beams *and a `Feeder Link` declared down to it*. Over
  the `Regenerative Payload` (`starlink-gen1-regenerative@1.0.0`) the satellite judges the packet
  and hands it on: down its own `Feeder Link`, or over the `Inter-Satellite Link` s when it has none.
* **Which satellites feed the station.** A `Feeder Station` has a few antennas and serves the
  satellites it tracks. In the *direct* cases the station is fed from the two satellites whose
  beams pass over the park, as in the second experiment. In the *relay* cases it is fed from one
  satellite only in each passage, three planes west of the park's: plane 17, satellite 19, which
  stands 1,603 km west of the park while `sat-1` serves it — 13.4° up, above the constellation's
  minimum elevation — and plane 64, satellite 0, which stands 1,609 km away at 13.3° while `sat-2`
  serves it; the station's one dish is aimed at the first and serves both, the second standing
  0.4° from its aim. The satellites serving the park have no `Feeder Link` of their own, and a
  packet reaches the station only over three `Inter-Satellite Link` s: from plane 20 over planes 19
  and 18 to 17, and from plane 67 over planes 66 and 65 to 64, each link about 523 km long. The
  experiment as it was first written declared the first chain alone, and `sat-2` reached no
  station, so its relay cases lost the second passage for a reason the case did not mean; the
  second chain is the first's counterpart in the mirrored sky of the second passage, and it has
  been declared since the cases were written again on the rebuilt park.
* **The radios the regenerative cases assume.** The satellites carry a feeder dish of 40 dBi, 60°
  wide at half power, transmitting at 40 dBm, and radios for their links at 30 GHz — the uplink half
  of Ka band, apart from the feeder downlink's 20 GHz — at 30 dBm with the antenna the
  constellation gives them. The dish is pointed 45° below the western horizon of the scenario's
  frame, as the cases were first written; the engine holds a node's pointing fixed in that frame
  and does not turn it towards a station, so the dish gives the station 33 dBi while a satellite is
  over the park and the floor of its pattern, 20 dBi, while a satellite feeds the station from the
  west. These are assumptions: the feeder antenna of a regenerative satellite is not public.

The four runs were made with seed 42 on the machine the other satellite experiments were measured
on (an Apple M4 Max with 128 GB, macOS 26.7) and archived; their figures are read by
`scenarios_examples/leo_regen/measures.py` and kept in `scenarios_examples/results/
leo_regen_measures.csv`. Each was given the second experiment's budget of 1,200 s and 8 GB, and
each kept within it: the transparent direct case took 878 s and 7.00 GB, the regenerative direct
1,193 s and 7.16 GB, the transparent relay 855 s and 4.79 GB, and the regenerative relay 1,186 s
and 7.20 GB — the regenerative ones by 0.6 and 1.2 percent of its time, for their satellites carry
three radios where a transparent satellite carries two, and the coupling is rebuilt over every pair
of them ten times a second.

| Measure | Transparent, station over the park | Regenerative, station over the park | Transparent, station fed from afar | Regenerative, station fed from afar |
| --- | --- | --- | --- | --- |
| Run | `run-8921a69c6e98945c8146b07765b99135` | `run-0d6e6a356e03962078fb42cadf5d9f53` | `run-0c68fe87bdf74e32da2f4b1d15681f4e` | `run-35ee287bbdc8056e7c41f91c1085f6b3` |
| Mean share of time with service | 0.0029 | 0.0029 | 0.0029 | 0.0029 |
| Mean seconds without service, a terminal | 2,253.5 s | 2,253.5 s | 2,253.5 s | 2,253.5 s |
| Changes of satellite, a terminal | 1.00 | 1.00 | 1.00 | 1.00 |
| Changes of beam, a terminal | 5.95 | 5.95 | 5.95 | 5.95 |
| Throughput delivered, the park | 109 bit/s | 109 bit/s | 0 bit/s | 109 bit/s |
| Delay of a delivered packet | 35.98 ms | 36.84 ms | — | 50.25 ms |
| Share of packets lost | 0.9973 | 0.9973 | 1.0000 | 0.9973 |
| Packets offered / delivered | 176,692 / 479 | 176,692 / 479 | 176,692 / 0 | 176,692 / 479 |
| Hops of a delivered packet | 2.00 | 3.00 | — | 6.00 |

Beside them, the same four cases on the park before it was rebuilt — 25 terminals standing still,
95,423 packets offered, the Feeder Station the end of the traffic, on the engine before the timing
of the radio interface joined the satellite line — delivered 288 packets with the station over the
park over either payload, at 135.89 ms when transparent and 137.20 ms when regenerative; nothing
over the `Transparent Payload` with the station fed from afar; and 186, the first passage alone, at
157.10 ms over the `Regenerative Payload`. The transparent direct case is the second experiment's
main case with six satellites more declared, which take no part, and delivers under this engine what
that case delivers in its record, 479 packets at 35.98 ms; the control of the second experiment
gives what it recorded, for no satellite takes part in it. Against the 288 delivered before the
rebuild, one thing is the engine's: the engine that measured them read the beams that judge a packet
in a frame mirrored against the one the geometry reads them in and put on the air the packets
offered at the edge of the pattern, which this engine refuses before the air ("One correction on the
way").

The README sets the measures out in full, with what each figure rests on; what they say:

* **The service is no part of the payload's.** A terminal has service for 6.5 s of the 2,260 in
  every case, with the same changes of satellite and of beam: the beams say where a terminal is
  served, and the payload whether the packets offered then reach the station.
* **With the station fed from the satellites over the park, judging twice costs 0.9 ms and not a
  packet.** Both payloads deliver the same 479 of the 176,692 packets offered — every packet that
  goes on the air while a beam holds its terminal, 304 in the first passage and 175 in the second —
  over one radio path for the `Transparent Payload` (35.98 ms) and two for the `Regenerative
  Payload` (36.84 ms), the difference being the 3.00 ms a regenerative satellite takes to hand the
  packet on from a slot of its own; each then rides the station's backhaul to the core.
* **With the station fed from afar, the transparent payload carries nothing.** No packet goes on the
  air. A `Transparent Payload` is one radio path and uses no `Inter-Satellite Link`, so a terminal's
  only way to the station is a `Feeder Link` declared from the satellite that serves it, and the
  relay cases declare none from the satellites over the park — the engine's way of saying a station
  fed from afar, since it cannot place the station far from the park. Every packet is `NO_ROUTE` at
  its terminal. The radio of that path stands as it does in the direct case — the station under the
  satellites over the park, 550 km from them and in their beams, in the same band — so it is the
  declaration that stops it and not the satellite's antenna, the range or the band; what the aim of
  the station's single dish would cost on top of that, 30 dB and four transmissions of fifteen sent
  again, is in the README, and for one pedestrian's passage no packet.
* **The regenerative payload carries every packet it is given a way for, in each passage, and its
  delay is the delay of its legs.** All 479 — the same 304 and 175 the direct cases deliver —
  travel six legs, judged on each: the uplink, three `Inter-Satellite Link` s that carry all 1,437
  transmissions without a failure at −66.4 dBm and 22.6 dB, the `Feeder Link` of about 1,600 km, and
  the backhaul. That `Feeder Link` is the weak leg at −79.8 dBm and 9.2 dB, where the direct case
  has −56 dBm and 33 dB: 11 dB of it is the range and 13 dB the satellite's feeder dish, which
  points away from the station and gives it the floor of its pattern; 62 of its 541 transmissions
  fail and are sent again, and none of the 479 is lost. The mean delay is 50.25 ms against 36.84 ms
  when the satellite forwards straight down: 2.91 ms to the first link and 3.00 ms to each of the
  next two, and 7.54 ms on the long `Feeder Link` against 3.00 ms on the direct one; the least
  delay of each run, 18.78 ms against 6.30 ms, shows the same 12.5 ms without the wait of the
  VSAT's frame, which sets the mean in every case.

What the experiment does not measure: a `Feeder Station` far from the terminals, which the engine
cannot place soundly (below); a link cut, for each chain declares one way only — that the traffic
takes another way at the next reading of the rule is shown by the engine's test,
`tests/test_satellite/test_satellite_routing.py`, and not by a full run; the packets a station
sends down to the terminals, which the park's traffic does not have; and the other shells of the
constellation, by the convention of the record's fourth round.

### What is assumed, and what is left

* **The pattern of the beams is fixed about the nadir** for a low orbit, as TR 38.821 lays it out
  for its calibration; it moves with the satellite, as the owner chose (Q51). In Ku band the
  nineteen beams are a few tens of kilometres across and a terminal on the ground is served for
  seconds around the closest approach of a pass. In S band the pattern spans some 400 km at
  1,200 km, but the satellites of the preset at 1,200 km pass the park at no more than 76 degrees
  of elevation, with the park 300 km from the point beneath them, so the preset serves the park
  not at all; the geostationary preset points its central beam at the target of 45 degrees of
  elevation the report names, which is not the park either. How a satellite steers its pattern over a terminal — towards the
  place the scenario is about, or in a wider field of view — is a decision for the work on beams.
  The second experiment (above) shows what the pattern as it stands does to a whole park: under
  the first shell of Starlink a terminal is served for 6.5 s of 2,260, in two passages.
* **The feeder segment of a transparent path radiates nothing into other receivers.** The
  transmission the engine puts on the air for a transparent path is the ground sender's; the
  satellite's retransmission on the feeder link is read for the wanted channel only, and a
  co-channel gateway elsewhere does not hear it as interference.
* **Interference on the uplink at the satellite is not forwarded**: the interferers of a
  transparent path are those that reach the ground receiver directly.
* **One carrier to a Radio Interface.** The engine gives an interface one `band_center_hz`; the
  uplink and the downlink of a real link use two. The loss of a link is read at the frequency of
  the interface that transmits on it, and the antenna of a satellite at the band's representative
  frequencies as the preset derives them.
* **The Regenerative Payload is built, and what it cannot show yet is a station far away.** A
  `Feeder Station` more than some tens of kilometres from a scenario's origin has no sound place in
  the engine: a node's place is metres in the frame of that origin, and a point carried a thousand
  kilometres along its tangent plane stands a hundred kilometres above the ground. The fourth
  experiment therefore feeds its station from a satellite away from the park instead of moving the
  station (above); giving a node an Earth position of its own is a decision for the owner. A second
  thing stands in the way of the same case over a `Transparent Payload`: the model gives a
  transparent satellite no antenna for its `Feeder Link` but the beams that serve the ground, which
  lie about the nadir and are a few tens of kilometres across, so a station outside them is out of
  its reach — the path stands only while the station stands in one of them. A satellite in service
  beams to its gateways with an antenna of its own. The `Regenerative Payload` has one, the radio
  the scenario mounts on its `feeder` interface; whether the `Transparent Payload` is given one is
  for the owner to decide. A third thing is how that radio is pointed. The engine holds a node's
  pointing fixed in the frame of the scenario, in orbit as on the ground, and does not turn an
  antenna towards the node it serves. The fourth experiment's feeder dish is pointed as its cases
  first pointed it, 45 degrees below the western horizon, so the station stands 45 degrees off its
  axis while a satellite is over the park and behind it while a satellite feeds the station from
  the west, at the floor of the pattern; the relay cases carry their `Feeder Link` there, at −79.8
  dBm and 9.2 dB, and send 62 of its 541 transmissions again. A satellite in service aims its
  feeder antenna at the gateway it feeds; to point the cases' dish at the station would give the
  direct cases 7 dB more on that leg and the relay cases 20 dB more, and it is a change to the
  experiment's assumptions, so it is left as it is for the owner to decide.
* **The antenna of an `Inter-Satellite Link` is one number.** The constellation gives each end of a
  link a gain — 40 dBi by default, an assumption — that the link has towards its other end and
  nothing else says; the pattern of a steerable aperture, and how far it rejects a satellite it is
  not aimed at, are not modelled. A satellite hears the peer its link joins through that antenna,
  and any other satellite through the antenna the scenario mounts.
* **The twin's instant estimate** (`wsim/twin/coverage.py`) reads a propagation model that is not
  `prop.log_distance.v1` as free space; it does not take the channel of TR 38.811 yet.

## The timing of the radio interface, as built (N4)

The third milestone of the satellite line (ADR-0015, "The timing of the radio interface"): the
timing that Release 17 prescribes for a non-terrestrial network, kept by the engine as timers and
offsets and never as messages on the air. The module is `wsim/engine_ref/ntn_timing.py`; the state
machines are wired into `mac.py`, `prb.py`, `traffic.py` and `world.py`, and a checkpoint carries
them (`wsim.engine_ref.world/4`). Nothing of it exists unless a scenario names a `Constellation`
and a `Radio Interface` declares the timing under `ntn_timing` of its MAC primitive
(`mac.tdma.v1`, `mac.prb_ofdma.v1`); the compiler refuses the declaration anywhere else. A
scenario on the ground runs as it did. A satellite scenario that declares nothing reads none of
this timing, but shares the correction of the frame the beams that judge a packet are read in
("One correction on the way"), so its result is not what the engine before that correction gave.
Every field of the declaration is optional: one left
out is taken from the `Constellation` (its `timing`), then from the orbit and the sets of Release 17.
The specifications are TS 38.211 V17.7.0, TS 38.213 V17.7.0, TS 38.214 V17.7.0, TS 38.331 V17.7.0 and
TR 38.821 V16.2.0.

### The timing advance

| Quantity | As built | Source |
| --- | --- | --- |
| The terminal's own component, `N_TA,adjUE` | Twice the one-way delay of the `Service Link`, computed at each instant from the terminal's position and the satellite's ephemeris | TS 38.213 clause 4.2: "a UE pre-compensates the two-way transmission delay on the service link … based on `N_TA,adjUE` that the UE determines using the serving satellite position … and its own position" |
| The common component, `N_TA,adjcommon` | Twice the one-way delay between the gateway — the uplink time synchronization reference point, where downlink and uplink frames are aligned — and the satellite: the `Feeder Link`'s round trip | TS 38.213 clause 4.2: "`Delay_common(t)` provides a distance at time `t` between the serving satellite and the uplink time synchronization reference point divided by the speed of light"; `ta-Common`, `ta-CommonDrift` of TS 38.331 (relayed per beam as the common timing advance; TR 38.821 clause 6.3.4) |
| The constant `N_TA,offset` | `25600·T_c` in FR1, with `T_c = 1/(480 kHz·4096)`: 13.02 µs | TS 38.211 clause 4.3.1; TS 38.213 clause 4.2 |
| The advance, `T_TA` | `(N_TA,offset + N_TA,adjcommon + N_TA,adjUE)·T_c`, by which uplink frame `k` starts before downlink frame `k` at the terminal | TS 38.211 clause 4.3.1 |
| What remains, the residual | The scenario's `timing_advance_residual_s`, zero unless set: the part of the round trip the compensation leaves out, so the uplink reaches the gateway that much after its frame | ADR-0015, "The timing of the radio interface" |
| Where the gateway hears uplink slot `k` | At the start of slot `k` of its own frame, less `N_TA,offset·T_c` — for a terminal beneath the satellite and for one at the rim of the pattern alike: `test_an_uplink_with_its_timing_advance_arrives_in_the_slot_its_grant_named` | TS 38.211 clause 4.3.1; TR 38.821 clause 6.3.4, Option 1 with the full timing advance |

### The timing of the schedule and of HARQ

| Quantity | As built | Source |
| --- | --- | --- |
| The scheduling offset `K_offset` | Per beam, the least number of slots that covers the round trip between the gateway and the reference point of the beam — the place where the axis of the beam meets the ground — unless the interface or the constellation declares one; a declared one lies in 1 to 1023. Eight slots at 550 km, seventeen at 1,200 km, five hundred over the geostationary orbit's central beam | `cellSpecificKoffset-r17 INTEGER(1..1023)`, TS 38.331; "single reference point per beam", TR 38.821 clause 6.3.4; "per beam or per-cell", TR 38.821 clause 6.2.1.2 |
| The PUSCH timing `K2` | The least of the declared set — `j` to `j+3`, and `j` is one slot at 15 kHz for a terminal of processing capability 1 — with which the terminal meets its preparation time: `(K2 + K_offset)·T_slot ≥ 2·(d_service + d_feeder) + N2·T_symbol + N_TA,offset·T_c` | TS 38.214 Table 6.1.2.1.1-2 (`K2 = j, j+1, j+2, j+3`) and Table 6.4-1 (`N2 = 10` symbols at µ = 0); `K2` in 0 to 32 |
| The slot a grant names | A grant received in downlink slot `n` names uplink slot `n + K2 + K_offset`; a request for a grant reaches the gateway one delay of the path after the packet is queued, and the grant is made in the gateway's next slot | TS 38.214, the clause on PUSCH timing: "`K_s = n·2^(µ_PUSCH−µ_PDCCH) + K2 + K_offset·2^(µ_PUSCH−µ_Koffset)`" |
| The HARQ-ACK timing `K1` | The least of the declared set with which the terminal meets its decoding time, `(K1 + K_offset)·T_slot ≥ 2·(d_service + d_feeder) + N1·T_symbol + N_TA,offset·T_c`; one slot unless declared; a declared set holds one to eight values, each from 0 to 15 or from 16 to 31 | `dl-DataToUL-ACK SEQUENCE (SIZE(1..8)) OF INTEGER(0..15)` and `DL-DataToUL-ACK-v1700 ::= SEQUENCE (SIZE (1..8)) OF INTEGER (16..31)`, TS 38.331 — "The dl-DataToUL-ACK-v1700 is applicable for NTN and dl-DataToUL-ACK-r17 is applicable for FR2-2", so the set `dl-DataToUL-ACK-r17` of −1 to 127 is not accepted; TS 38.214 Table 5.3-1 (`N1 = 8` symbols at µ = 0) |
| The HARQ-ACK on a downlink block | A block received in downlink slot `r` is acknowledged in uplink slot `r + K1 + K_offset`, which reaches the gateway at its start | TS 38.213 clause 9.1.2: "a slot `n + k` for a PUCCH transmission … corresponds to a slot `n + k + 2^(µ−µ_Koffset)·K_offset`"; TR 38.821 clause 6.2.1.2 |
| The feedback on an uplink block | The gateway judges a block in the slot it arrived in and sends its feedback in the next slot; the acknowledgement of a downlink block is acted on in the slot after the one it arrived in | The specifications leave the gateway's feedback timing to the network; one slot is the engine's assumption |
| A retransmission | Of an uplink block sent in slot `k`: uplink slot `k + 1 + K2 + K_offset`. Of a downlink block sent in slot `r`: downlink slot `r + 1 + K1 + K_offset`. The same HARQ process carries it, and nothing else does before | TS 38.214, the clauses on PUSCH and PDSCH timing; the HARQ round trip is ten slots at 550 km, nineteen at 1,200 km and 502 over the geostationary orbit |
| The HARQ processes | The uplink has sixteen, or thirty-two when declared; the downlink eight unless declared, and a declared count is one of 2, 4, 6, 10, 12, 16, 32. A process is occupied from the slot its block was sent in until its retransmission's slot, whether the verdict was an acknowledgement or not | TS 38.214 clause 6.1 ("For uplink, 16 HARQ processes per cell are supported by the UE, or subject to UE capability, a maximum of 32") and clause 5.1 ("a maximum of 16 … or … 32 …; … a default number of 8 processes"); `nrofHARQ-ProcessesForPDSCH`, `nrofHARQ-ProcessesForPDSCH-v1700`, `nrofHARQ-ProcessesForPUSCH-r17`, TS 38.331 |
| A declaration too small for the path | The greatest `K1` of a `Base Station`'s declaration, and the greatest `K2` of any other interface's, each with the scheduling offset — the declared one, or the one the round trip at the reference point of a beam gives — must let a terminal of every beam of the satellites the interface is linked to meet its processing time: `(max + K_offset)·T_slot ≥ round trip + N·T_symbol + N_TA,offset·T_c`. A declaration that gives less is refused when the world is built, with a `SchemaValidationError` that names the orbit; before, no grant could name a slot for such a block, and a downlink stopped on an assertion while an uplink sent nothing and recorded nothing | TS 38.214 Tables 5.3-1 and 6.4-1 (the processing times `N1` and `N2`); TS 38.213 clause 9.1.2 and TS 38.214, the clause on PUSCH timing; `test_a_declaration_too_small_for_the_round_trip_of_the_orbit_is_refused` |
| The feedback switched off | Per process, by number (`feedback_disabled_processes`): the process is free for the next slot as soon as its block has left, and a block the gateway did not receive is asked for again by the radio link control after the round trip, then granted as a new packet | `downlinkHARQ-FeedbackDisabled-r17 BIT STRING (SIZE(32))`, TS 38.331; TR 38.821, the clause on HARQ ("configurable on a per UE and per HARQ process basis") and clause 7.2.2 (`t-Reassembly`) |
| The measures | For each terminal, the seconds in which it had a block in flight or ready, and the seconds in which one was ready and no process could carry it; their ratio is the share of the time it waited for a feedback. A slot the interface gave up because a signal was arriving on it, or because a packet longer than a slot was still on the air, counts among the seconds with a block when one was ready or in flight, and as waiting only when no HARQ process could carry the block: the guard held the block, not a feedback | `TerminalServiceRecord.uplink_harq_active_s`, `uplink_harq_wait_s`, `uplink_harq_wait_share`, and the three of the downlink; `test_a_slot_given_up_because_a_signal_is_arriving_counts_as_time_with_a_block_ready` |

### The guard between receiving and transmitting

| Quantity | As built | Source |
| --- | --- | --- |
| The transition times `N_Rx-Tx` and `N_Tx-Rx` | `25600·T_c` in FR1, 13.02 µs each, unless the interface declares `half_duplex_guard_s` | TS 38.211 Table 4.3.2-3: "Transition time `N_Rx-Tx` and `N_Tx-Rx` … FR1: 25600" |
| Judged when a signal arrives | A signal that reaches a `Radio Interface` while it transmits, or within `N_Tx-Rx·T_c` after it stopped, is not received: `HALF_DUPLEX_BLOCKED` | TS 38.211 clause 4.3.2: "not expected to receive in the downlink … earlier than `N_Tx-Rx·T_c` after the end of the last transmitted uplink symbol" |
| Judged when a transmission leaves | A `Radio Interface` begins no transmission while a signal is arriving at it, nor within `N_Rx-Tx·T_c` after one has passed: the slot is given up and the next one is looked at | TS 38.211 clause 4.3.2: "not expected to transmit in the uplink … earlier than `N_Rx-Tx·T_c` after the end of the last received downlink symbol"; TS 38.213 clause 17.2: "A half-duplex UE … is not capable of simultaneous transmissions and receptions" |

The gap is held on both sides by a test that declares a guard wider than the space the geometry
leaves between a reception and a transmission — 950 µs against 944.7 µs in the scenario of the
guard (`test_the_guard_declared_is_kept_however_wide_it_is`): with the 13.02 µs of FR1 that space
alone would keep the two apart, and the rule could be switched off on either side without the
test seeing it.

### The third experiment: the price of the timing over a satellite

`scenarios_examples/ntn_timing_leo_550.json`, `ntn_timing_leo_1200.json` and `ntn_timing_geo.json`
run one terminal, one satellite and one gateway over a `Transparent Payload` with the same traffic
— a 64-byte packet every slot — under three orbits, with the feedback on and off. The figures are
in `scenarios_examples/README.md`, "Satellites: the price of the timing of the radio interface",
and in `scenarios_examples/results/ntn_timing_harq.csv`; the budget of each run was 60 s and 1 GB,
and the three experiments took 17.2 s and 368 MB, 36.9 s and 424 MB, and 13.5 s and 194 MB.

The low arm runs at 550 km, on the first shell of Starlink, because the platform ships no
constellation at the 600 km of TR 38.821 and a document run from the command line can name only
the four presets. At either height the figures of the timing are the same — the scheduling offset
covers the round trip inside sixteen HARQ processes, so nothing is waited and every slot carries a
block — but not the offsets themselves: four legs of 550 km take 7.34 ms and give eight slots and a
HARQ round trip of ten, where four legs of 600 km take 8.005 ms and would give nine and eleven. The
orbit of 600 km is held by a test
(`test_a_terminal_under_geostationary_and_under_leo_satellites_get_different_offsets`).

| Orbit | `K_offset` | HARQ round trip | Waiting with the feedback on | Rate kept | Waiting with the feedback off | Rate kept |
| --- | --- | --- | --- | --- | --- | --- | --- |
| LEO, 550 km | 8 slots | 10 slots | 0.0 % | 100 % | 0.0 % | 100 % |
| LEO, 1,200 km | 17 slots | 19 slots | 15.8 % | 84 % | 0.0 % | 99 % |
| GEO, 35,786 km | 500 slots | 502 slots | 96.8 % | 3 % | 0.0 % | 100 % |

The share waited is one less sixteen over the HARQ round trip, and nothing when the round trip fits
in sixteen slots: at 550 km the timing of Release 17 costs no throughput at all, which is what
sixteen processes buy; over the geostationary orbit sixteen are a thirtieth of what the round trip
needs, and the feedback has to be switched off for the link to carry a block a slot.

### One correction on the way

The beams that judge a packet (`ntn_link.py`) were read in a frame mirrored against the one the
geometry reads them in (`beams.py`): the axis `u` was taken along the satellite's motion where the
geometry takes `v`. For a pattern laid out about the nadir, as a low orbit's is, the nearest beam
is the same either way; for the geostationary preset, whose central beam is pointed 45 degrees off
the nadir, the channel looked where the geometry never puts a terminal, and nothing was served. The
channel now reads the same axes as the geometry, as ADR-0015 says it should.

A scenario whose interfaces declare no timing shares the correction, since it is in the channel and
not in the timing. Over the bent-pipe scenario of the tests the first second gives the same records
as before, all failed in the header; six seconds give 49 packets failed in the header and 11 refused
with `LINK_OUTAGE` at the edge of the pattern, where the engine before the correction refused 5. A
digest of those six seconds is pinned by
`test_a_satellite_scenario_that_declares_no_timing_reads_none_of_the_timing`.
