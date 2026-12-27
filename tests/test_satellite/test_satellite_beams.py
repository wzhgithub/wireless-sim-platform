"""The beams of a satellite: how many a constellation gives its satellites, where each lies, and
which one holds a terminal as the beams sweep over it (ADR-0015, "Beams"; Q51).

The beams move with the satellite — the owner's choice — so a terminal passes from beam to beam as
its satellite goes over. That passage is a ``Cell Handover`` that follows the terminal's place,
needs no policy, and is counted apart from a change of satellite. The geometry is pure
(:mod:`wsim.engine_ref.beams`); what the engine makes of it is in :mod:`wsim.engine_ref.satellites`.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import jsonschema
import numpy as np
import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    interface,
    knob_commit,
    profile,
)
from test_engine_ref_twin.test_checkpoint_resume import assert_resumed_metrics

from presets_examples.constellations import (
    BUILTIN_CONSTELLATION_BUILDERS,
    ConstellationBuilder,
    service_link_parameters,
)
from test_satellite.support import (
    BENT_PIPE_POWER_DBM,
    NARROW_SERVICE_BAND,
    NTN_PROPAGATION,
    S_BAND,
    TEST_CONSTELLATION_REF,
    beam_index_by_the_orbits,
    feeder_downlink,
    feeder_interface,
    orbiting_constellation,
    satellite_node,
    single_pass_scenario,
)
from wsim.compiler import compile_scenario
from wsim.contracts import (
    FailureReasonCode,
    LinkRole,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
)
from wsim.contracts.constellation import (
    PARK_LATITUDE_DEG,
    PARK_LONGITUDE_DEG,
    Constellation,
)
from wsim.contracts.models import GroundOrigin
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.beams import beam_layout, layout_of, satellite_axes, uv_coordinates
from wsim.engine_ref.ntn_channel import (
    SatelliteParameterSet,
    beam_boresights,
    calibration_cases,
    calibration_link_budget,
    payload_parameters,
)
from wsim.engine_ref.orbits import ground_position_m, local_axes, satellite_state, to_local_frame
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS
from wsim.runtime.checkpoint import read_checkpoint

from .regen_support import grid_constellation

SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"
OVERHEAD_PHASE_DEG = 30.0
#: ``(center_hz, bandwidth_hz)`` of a link in Ka band: the feeder band of the test constellation,
#: and the band of the cases of TR 38.821 that serve a VSAT from a low orbit.
KA_BAND = (20e9, 20e6)
#: Where the terminal of the sweep stands: three kilometres east of the ground track, so that
#: it crosses the edges of the cells and not the corners where three cells meet.
TERMINAL_EAST_M = 3_000.0


# ---------------------------------------------------------------------------
# The contract: what a constellation says of its beams and its antenna
# ---------------------------------------------------------------------------


def constellation_document(**changes: Any) -> dict[str, Any]:
    return {
        "constellation_id": "leo-550",
        "version": "1.0.0",
        "name": "低轨 550 公里",
        "service_band": "S",
        "feeder_band": "Ka",
        "shells": [
            {
                "shell_id": "shell-1",
                "altitude_km": 550.0,
                "inclination_deg": 53.0,
                "plane_count": 1,
                "satellites_per_plane": 1,
            }
        ],
        **changes,
    }


def test_a_constellation_gives_its_satellites_nineteen_beams_by_default() -> None:
    built = Constellation.model_validate(constellation_document())

    assert built.beam_count == 19
    assert built.antenna_parameter_set == "set_1"
    assert built.antenna_orbit is None  # the tabulated orbit nearest each shell's altitude


def test_a_constellation_may_name_another_count_of_beams_in_whole_tiers() -> None:
    assert Constellation.model_validate(constellation_document(beam_count=7)).beam_count == 7
    assert Constellation.model_validate(constellation_document(beam_count=37)).beam_count == 37
    # A hexagonal layout holds 1 + 3·t·(t + 1) beams and no other count (TR 38.821 Table
    # 6.1.1.1-4).
    with pytest.raises(ValueError):
        Constellation.model_validate(constellation_document(beam_count=18))
    with pytest.raises(ValueError):
        Constellation.model_validate(constellation_document(beam_count=0))
    with pytest.raises(ValueError):
        Constellation.model_validate(constellation_document(antenna_parameter_set="set_3"))


def test_the_beam_fields_are_in_the_exported_schema_and_read_back_from_json() -> None:
    document = orbiting_constellation().model_dump(mode="json")
    schema: dict[str, Any] = json.loads(
        (SCHEMAS_DIR / "constellation.schema.json").read_text(encoding="utf-8")
    )

    jsonschema.validate(instance=document, schema=schema)
    assert {"beam_count", "antenna_parameter_set", "antenna_orbit"} <= set(schema["properties"])
    assert Constellation.model_validate(document) == orbiting_constellation()


@pytest.mark.parametrize("build", BUILTIN_CONSTELLATION_BUILDERS, ids=lambda b: b.__name__)
def test_a_preset_lays_its_beams_out_as_its_service_link_parameters_say(
    build: ConstellationBuilder,
) -> None:
    """The layout the engine draws for a preset's satellites is the one of TR 38.821 the preset
    takes its antenna from: the same count of beams and the same width of beam, in each band."""
    sky = build()
    for band in ("S", "Ku", "Ka"):
        parameters = service_link_parameters(sky, band=band)
        layout = layout_of(sky, sky.shells[0].altitude_km, band=band)

        assert layout.count == parameters.beam_count == 19
        assert layout.half_power_beamwidth_deg == pytest.approx(parameters.payload.hpbw_deg)


# ---------------------------------------------------------------------------
# The geometry of the beams: pure functions
# ---------------------------------------------------------------------------


def test_the_beams_of_a_satellite_at_600_km_in_s_band_are_laid_out_as_tr_38_821_prints_them() -> (
    None
):
    """TR 38.821 Tables 6.1.1.1-4 and 6.1.1.1-6: 19 beams in two tiers about a central beam at
    the nadir, each neighbour of a beam at the adjacent beam spacing."""
    layout = beam_layout(600.0, parameter_set=SatelliteParameterSet.SET_1, band="S")

    assert layout.count == 19
    assert layout.boresights.shape == (19, 2)
    assert layout.boresights[0] == pytest.approx((0.0, 0.0))  # the central beam first
    printed = beam_boresights(600.0, parameter_set=SatelliteParameterSet.SET_1, band="S")
    assert (layout.boresights == printed).all()
    payload = payload_parameters(SatelliteParameterSet.SET_1, "LEO-600", "S")
    spacing = math.sqrt(3.0) * math.sin(math.radians(payload.hpbw_deg / 2.0))
    distances = sorted(math.hypot(*row) for row in layout.boresights)
    assert distances[1:7] == pytest.approx([spacing] * 6, rel=1e-9)
    # A beam's cell reaches its half-power contour at its corners.
    assert layout.cell_radius == pytest.approx(math.sin(math.radians(payload.hpbw_deg / 2.0)))
    assert layout.tx_max_gain_db == pytest.approx(payload.tx_max_gain_db)
    assert layout.rx_max_gain_db == pytest.approx(payload.rx_max_gain_db)
    # The layout carries the whole antenna of the band, so that the channel of a packet reads it
    # too, and not a second layout of its own.
    assert layout.parameter_set == SatelliteParameterSet.SET_1
    assert layout.orbit == "LEO-600"
    assert layout.g_over_t_db_per_k == pytest.approx(payload.g_over_t_db_per_k)


def test_a_place_on_the_ground_is_one_point_of_the_uv_plane_of_the_satellite() -> None:
    """The point beneath the satellite is the origin of the UV plane. The ``v`` axis points along
    the satellite's track over the ground and the ``u`` axis across it, to the east of a satellite
    that travels north: a place a hundred kilometres along the track lies on ``v``, and a place a
    hundred kilometres east of it lies on ``u``, each at a hundredth of the altitude per
    kilometre."""
    constellation = orbiting_constellation()
    state = satellite_state(constellation.shells[0], 0, 0, 0.0)
    axes = satellite_axes(state)
    east, north, up = local_axes(30.0, 120.0)

    beneath = ground_position_m(30.0, 120.0)
    assert uv_coordinates(state.position_m, axes, beneath) == pytest.approx((0.0, 0.0), abs=1e-12)
    assert to_local_frame(state.position_m, 30.0, 120.0)[:2] == pytest.approx((0.0, 0.0), abs=1.0)

    # Along the track: the satellite's motion over the ground, made horizontal at the place
    # beneath it.
    track = state.velocity_mps - float(state.velocity_mps @ up) * up
    place = beneath + 100_000.0 * track / np.linalg.norm(track)
    along_v, along_u = uv_coordinates(state.position_m, axes, place)[::-1]
    assert along_u == pytest.approx(0.0, abs=1e-9)
    expected_deg = math.degrees(math.atan(100_000.0 / 550_000.0))
    assert math.degrees(math.asin(abs(along_v))) == pytest.approx(expected_deg, rel=0.02)

    # Across the track, to the east. The track itself is tilted from geographic north by the
    # Earth's turning — a few degrees at this latitude — so the place has a small ``v`` too.
    u_coord, v_coord = uv_coordinates(state.position_m, axes, beneath + 100_000.0 * east)
    assert u_coord > 0.0 and abs(v_coord) < 0.012
    assert math.degrees(math.asin(math.hypot(u_coord, v_coord))) == pytest.approx(
        expected_deg, rel=0.02
    )


def test_a_terminal_outside_every_beam_of_a_satellite_is_in_no_beam_of_it() -> None:
    """The footprint of 19 beams of Set 1 in S band from 550 km is about a hundred kilometres
    across; a terminal two hundred kilometres from the point beneath the satellite is in none."""
    constellation = orbiting_constellation()
    state = satellite_state(constellation.shells[0], 0, 0, 0.0)
    axes = satellite_axes(state)
    layout = layout_of(constellation, 550.0, band="S")
    east, _, _ = local_axes(30.0, 120.0)

    inside = layout.beam_at(
        *uv_coordinates(state.position_m, axes, ground_position_m(30.0, 120.0) + 20_000.0 * east)
    )
    outside = layout.beam_at(
        *uv_coordinates(state.position_m, axes, ground_position_m(30.0, 120.0) + 200_000.0 * east)
    )

    assert inside is not None and inside.off_axis_deg < layout.half_power_beamwidth_deg / 2.0
    assert outside is None


def test_a_direction_is_placed_alike_found_one_at_a_time_and_among_many_at_once() -> None:
    """The engine finds the beam of one terminal at a time; the layout also places many directions
    at once. Over the boresights, a grid across the footprint and ground beyond every beam, the
    two give the same beam, the same angle off its axis and the same gain to a millionth of a
    decibel: there is one account of where a beam reaches and of what it sends towards a place."""
    layout = beam_layout(600.0, parameter_set=SatelliteParameterSet.SET_1, band="S")
    across = np.linspace(-0.25, 0.25, num=41)
    grid = np.stack(np.meshgrid(across, across), axis=-1).reshape(-1, 2)
    directions = np.vstack((layout.boresights, grid))

    one_at_a_time = [layout.beam_at(float(u), float(v)) for u, v in directions]
    index, off_axis_deg, gain_db = layout.beams_at(directions)

    placed = 0
    for position, found, angle, gain in zip(
        one_at_a_time, index, off_axis_deg, gain_db, strict=True
    ):
        if position is None:
            assert found == -1
            continue
        placed += 1
        assert found == position.index
        assert angle == pytest.approx(position.off_axis_deg, abs=1e-9)
        assert gain == pytest.approx(position.gain_db, abs=1e-9)
    assert placed > 400  # most of the grid lies in the footprint


# ---------------------------------------------------------------------------
# In the engine: the beam a terminal is in, and its passage from beam to beam
# ---------------------------------------------------------------------------


#: Where the satellite of the sweep stands at the start: 0.7° of phase, about 11 s of its flight,
#: before the park's zenith. From there the terminal, three kilometres east of the ground track,
#: is held by five beams in turn as the footprint passes over it from the north, and is left
#: behind about 24 s after the start.
SWEEP_PHASE_DEG = OVERHEAD_PHASE_DEG - 0.7
SWEEP_DURATION_S = 28.0


def sweep_scenario(*, duration_s: float = SWEEP_DURATION_S) -> ScenarioSpec:
    """One terminal three kilometres east of the park's origin, linked to the satellite of the
    sweep. No traffic."""
    builder = ScenarioBuilder("beam-sweep", duration_s=duration_s)
    builder.with_propagation("prop.free_space.v1")
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(TERMINAL_EAST_M, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    spec = builder.build()
    return spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def prepared(
    spec: ScenarioSpec, constellation: Constellation | None = None
) -> ReferenceDiscreteEventAdapter:
    from wsim.compiler import compile_scenario

    sky = constellation if constellation is not None else orbiting_constellation()
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={(sky.constellation_id, sky.version): sky},
    )
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    return adapter


def ue_view(adapter: ReferenceDiscreteEventAdapter) -> Any:
    return adapter.snapshot_views(["node:ue"])["node:ue"]


def beam_handovers_of(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return [
        event for event in adapter.collect_trace_events() if event.event_kind == "beam_handover"
    ]


def test_a_terminal_under_the_central_beam_is_in_the_central_beam() -> None:
    """The point beneath the satellite is the centre of its central beam. The terminal three
    kilometres east of it is still in that beam, three kilometres off its axis — a third of a
    degree — and so at the beam's greatest gain within a tenth of a decibel."""
    constellation = orbiting_constellation()
    adapter = prepared(sweep_scenario(), constellation)
    payload = payload_parameters(SatelliteParameterSet.SET_1, "LEO-600", "S")

    assert ue_view(adapter).extra["satellite_beam_index"]["sat-1"] == 0
    # By the layout of the beams, at the satellite's place at the start: the terminal stands
    # three kilometres off the axis of the central beam and at its greatest gain.
    east, _, up = local_axes(30.0, 120.0)
    place = ground_position_m(30.0, 120.0) + TERMINAL_EAST_M * east + 1.5 * up
    state = satellite_state(constellation.shells[0], 0, 0, 0.0)
    layout = layout_of(constellation, 550.0, band="S")
    beam = layout.beam_at(*uv_coordinates(state.position_m, satellite_axes(state), place))

    assert beam is not None
    assert beam.index == 0
    assert beam.off_axis_deg == pytest.approx(
        math.degrees(math.atan(3_000.0 / 550_000.0)), rel=0.02
    )
    assert beam.gain_db == pytest.approx(payload.tx_max_gain_db, abs=0.1)


def test_the_terminal_passes_from_beam_to_beam_as_the_beams_sweep_over_it() -> None:
    """The satellite travels north at 7.6 km/s and its beams go with it, so the terminal, standing
    still, is held by one beam after another. The footprint of 19 beams is about 190 km along the
    track; the terminal crosses it in about 23 s through five cells — one of the outer tier at each
    end and the central beam in the middle — and none of them twice."""
    adapter = prepared(sweep_scenario(), orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG))
    layout = layout_of(orbiting_constellation(), 550.0, band="S")

    held: list[tuple[float, int | None]] = []
    for step in range(0, 281):
        adapter.step_until(step * 0.1)
        beam = ue_view(adapter).extra["satellite_beam_index"].get("sat-1")
        held.append((adapter.current_time_s, beam))

    held_steps = [step for step, (_, beam) in enumerate(held) if beam is not None]
    assert held[held_steps[0]][0] == pytest.approx(1.0, abs=1.5)
    assert held[held_steps[-1]][0] == pytest.approx(24.0, abs=1.5)
    cells: list[int] = []
    for step in held_steps:
        index = held[step][1]
        assert index is not None
        if not cells or cells[-1] != index:
            cells.append(index)
    assert len(cells) == 5
    assert len(set(cells)) == 5
    assert cells[2] == 0
    distance = [math.hypot(*layout.boresights[index]) for index in cells]
    assert distance[0] > 1.7 * layout.cell_radius and distance[-1] > 1.7 * layout.cell_radius
    assert distance[2] == pytest.approx(0.0)


def test_a_passage_from_beam_to_beam_is_a_cell_handover_counted_apart_and_traced() -> None:
    spec = sweep_scenario()
    adapter = prepared(spec, orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG))

    adapter.step_until(spec.duration_s)

    events = beam_handovers_of(adapter)
    assert len(events) == 4
    assert ue_view(adapter).extra["beam_handover_count"] == 4
    # A few seconds in each beam: the cells are 36 km wide across the track, at 7.6 km/s.
    moments = [event.sim_time_s for event in events]
    gaps = [later - earlier for earlier, later in zip(moments, moments[1:], strict=False)]
    assert all(3.0 < gap < 9.0 for gap in gaps)
    for count, event in enumerate(events, start=1):
        assert event.target_id == "node:ue"
        assert event.payload["satellite_node_id"] == "sat-1"
        assert event.payload["handover_count"] == count
    # A cell joins the next along its edge: the two beams are neighbours in the lattice, one
    # beam's spacing apart.
    layout = layout_of(orbiting_constellation(), 550.0, band="S")
    spacing = math.sqrt(3.0) * layout.cell_radius
    for event in events:
        before = layout.boresights[event.payload["previous_beam_index"]]
        after = layout.boresights[event.payload["target_beam_index"]]
        assert math.hypot(*(after - before)) == pytest.approx(spacing, rel=1e-6)


def test_a_change_of_beam_is_not_a_change_of_satellite() -> None:
    spec = sweep_scenario()
    adapter = prepared(spec, orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG))

    adapter.step_until(spec.duration_s)

    view = ue_view(adapter)
    assert view.extra["beam_handover_count"] == 4
    assert view.extra["satellite_handover_count"] == 0
    assert view.extra["handover_count"] == 0  # no Serving Base Station changed either
    assert view.extra["serving_satellite_node_id"] == "sat-1"
    kinds = {event.event_kind for event in adapter.collect_trace_events()}
    assert "satellite_handover" not in kinds and "handover" not in kinds


def test_a_terminal_sees_the_power_it_receives_from_its_satellite_fall_as_it_leaves_the_beam() -> (
    None
):
    """The received power on the downlink is that of the link budget of TR 38.821 for the beam the
    terminal stands in: greatest near the centre of a beam, lower at its rim, and nothing once the
    footprint has passed."""
    adapter = prepared(sweep_scenario(), orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG))

    powers: list[float | None] = []
    for step in range(0, 281, 5):
        adapter.step_until(step * 0.1)
        powers.append(ue_view(adapter).extra["satellite_rx_power_dbm"].get("sat-1"))

    received = [power for power in powers if power is not None]
    assert len(received) > 20
    assert powers[-1] is None
    # The S-band handheld under Set 1 at 550 km receives about −76 dBm over 20 MHz near the
    # zenith: the satellite's EIRP density of TR 38.821 Table 6.1.1.1-1, 34 dBW/MHz for a beam,
    # already holds the gain of the satellite's antenna, and the beam adds its pattern about
    # that gain — nothing at its axis, 3 dB less at a cell's corner. The link budget beside it is
    # the test below. At the park's latitude there is no ionospheric scintillation.
    assert max(received) == pytest.approx(-76.4, abs=1.5)
    # The cells are laid out so that a terminal is never far below the power at the centre of a
    # beam: the corners of a cell stand on the half-power contour, 3 dB down, and the slant range
    # changes little over a footprint. The power varies by more than half a decibel over the pass
    # and by less than four.
    assert max(received) - min(received) == pytest.approx(2.5, abs=0.8)


#: A latitude within 20° of the magnetic equator, where TR 38.811 clause 6.6.6.1.4 takes the
#: ionospheric scintillation of S band — as the link budget of TR 38.821 does — and where the
#: engine, which reads the terminal's own latitude, takes it too.
EQUATORIAL_LATITUDE_DEG = 10.0


@pytest.mark.parametrize(
    ("band", "frequencies", "case_id", "level_dbm"),
    [
        ("S", S_BAND, "SC9", -79.3),  # the handheld: no antenna gain of its own
        ("Ka", KA_BAND, "SC6", -87.6),  # the VSAT: an antenna of 39.8 dBi at 20 GHz
    ],
)
def test_the_power_a_terminal_receives_at_the_axis_of_a_beam_is_the_link_budget_of_tr_38_821(
    band: str, frequencies: tuple[float, float], case_id: str, level_dbm: float
) -> None:
    """The power the engine says a terminal receives at the centre of a beam is the one the link
    budget of TR 38.821 clause 6.1.3 gives the same terminal at the same place, as the channel
    module computes it (:func:`~wsim.engine_ref.ntn_channel.calibration_link_budget`): the
    satellite's EIRP density over the channel — which holds the gain of its antenna — less the free
    space loss, the gases and the scintillations, plus the gain of the terminal's antenna. The gain
    of the satellite's antenna is in the EIRP and is not added a second time for the beam; counted
    twice, the figure stands above the budget by that gain — 30 dB for Set 1 in S band.

    The terminal stands within 20° of the magnetic equator, where the ionospheric scintillation of
    S band is taken, as the budget takes it; the satellite stands at the terminal's zenith at
    600 km, the orbit of LEO-600; the channel is 20 MHz wide. The budget holds a shadowing margin
    back for a handheld — 3 dB in Table 6.1.3.3-1 — a margin of design and not a loss of the
    median link: the engine's figure is the median one, under a clear sky, and is the budget's
    received power with that margin given back."""
    sky = orbiting_constellation(
        altitude_km=600.0, phase_offset_deg=EQUATORIAL_LATITUDE_DEG
    ).model_copy(update={"service_band": band})
    spec = single_pass_scenario(
        duration_s=0.1, ground_band=frequencies, satellite_band=frequencies
    ).model_copy(
        update={
            "ground_origin": GroundOrigin(
                latitude_deg=EQUATORIAL_LATITUDE_DEG, longitude_deg=PARK_LONGITUDE_DEG
            )
        }
    )
    adapter = prepared(spec, sky)
    case = next(item for item in calibration_cases() if item.case_id == case_id)
    budget = calibration_link_budget(
        case, direction="downlink", channel_bandwidth_hz=frequencies[1], elevation_deg=90.0
    )

    view = ue_view(adapter)

    assert view.extra["satellite_beam_index"] == {"sat-1": 0}  # the central beam, at its axis
    median_dbm = budget.received_power_dbm + budget.shadowing_margin_db
    assert view.extra["satellite_rx_power_dbm"]["sat-1"] == pytest.approx(median_dbm, abs=0.05)
    assert median_dbm == pytest.approx(level_dbm, abs=0.2)


# ---------------------------------------------------------------------------
# A beam is a cell with Physical Resource Blocks of its own
# ---------------------------------------------------------------------------


def beam_cell_scenario(*, west_m: float = -27_500.0) -> ScenarioSpec:
    """A satellite scheduling its downlink with ``mac.prb_ofdma.v1`` over two terminals in two of
    its beams, 55 km apart across its track, each sent a stream of packets that takes a whole
    slot's budget of one block. ``west_m`` is where the western terminal stands."""
    builder = ScenarioBuilder("beam-cells", duration_s=0.2)
    builder.with_propagation("prop.log_distance.v1", exponent=1.0)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface(
                "service",
                S_BAND,
                stack="mac.prb_ofdma.v1",
                stack_params={"scheduler": "rr", "total_prbs": 1},
            ),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue-east", "terminal", position=(27_500.0, 0.0, 1.5))
    builder.with_node("ue-west", "terminal", position=(west_m, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link(
        "sat-1", "service", "ue-east", "rf0", link_id="down-east", role=LinkRole.SERVICE
    )
    builder.with_link(
        "sat-1", "service", "ue-west", "rf0", link_id="down-west", role=LinkRole.SERVICE
    )
    for terminal in ("ue-east", "ue-west"):
        builder.with_flow(
            f"to-{terminal}", "sat-1", terminal, rate_pps=1000.0, packet_size_bytes=64, mcs=0
        )
    spec = builder.build()
    return spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def test_each_beam_of_a_satellite_has_its_own_resource_blocks() -> None:
    """Two terminals in two beams of one satellite are each offered the whole budget of a beam. A
    packet takes a slot's budget of one block, so with one budget for the satellite only one of
    the two would be sent in a slot; with one per beam, both are, slot after slot."""
    adapter = prepared(beam_cell_scenario())
    views = adapter.snapshot_views(["node:ue-east", "node:ue-west"])
    east = views["node:ue-east"].extra["satellite_beam_index"]["sat-1"]
    west = views["node:ue-west"].extra["satellite_beam_index"]["sat-1"]
    assert east != west  # two beams of the one satellite, each holding a terminal

    adapter.step_until(0.2)

    grants = [
        event.payload
        for event in adapter.collect_trace_events()
        if event.event_kind == "prb_allocation"
    ]
    # Both streams are flowing by the third slot: from then on each slot that carries anything
    # carries one packet to
    # each terminal, one block each, from the budget of its own beam.
    by_slot: dict[int, dict[str, int]] = {}
    for grant in grants:
        by_slot.setdefault(grant["slot_index"], {})[grant["node_id"]] = grant["prb_count"]
    assert by_slot[2] == {"ue-east": 1, "ue-west": 1}
    assert by_slot[4] == {"ue-east": 1, "ue-west": 1}
    # The satellite's blocks are those of all its beams.
    view = adapter.snapshot_views(["iface:sat-1:service"])["iface:sat-1:service"]
    assert view.extra["prb_total"] == 19
    assert view.extra["prb_used"] == 2


def test_a_run_resumed_from_a_checkpoint_keeps_a_budget_of_blocks_for_each_beam(
    tmp_path: Path,
) -> None:
    """How many cells a satellite's interface schedules is a property of the plan, not of the run:
    the interface has one budget of blocks for each of its beams however many times the run was
    resumed. A checkpoint taken at a slot boundary, while two terminals in two beams are being sent
    to, is resumed, and from the cut on the resumed run traces, delivers and measures what a run
    never interrupted does — one block to each terminal in each slot, from the budget of its own
    beam."""
    spec = beam_cell_scenario()
    sky = orbiting_constellation()
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={(sky.constellation_id, sky.version): sky},
    )

    def fresh() -> ReferenceDiscreteEventAdapter:
        adapter = ReferenceDiscreteEventAdapter()
        adapter.prepare(plan, {}, spec.base_seed)
        return adapter

    whole = fresh()
    whole.step_until(spec.duration_s)
    cut_s = 0.05  # a slot boundary: a slot lasts a millisecond
    saved = fresh()
    saved.step_until(cut_s)
    path = tmp_path / "cut.json"
    _, digest = saved.save_checkpoint(path)
    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, digest)
    resumed.prepare(plan, {}, spec.base_seed)

    # Before a slot is planned again, the interface's view counts the blocks of all 19 beams.
    view = resumed.snapshot_views(["iface:sat-1:service"])["iface:sat-1:service"]
    assert view.extra["prb_total"] == 19

    resumed.step_until(spec.duration_s)

    def grants_of(run: ReferenceDiscreteEventAdapter) -> list[dict[str, Any]]:
        return [
            event.payload
            for event in run.collect_trace_events()
            if event.event_kind == "prb_allocation"
        ]

    later = [grant for grant in grants_of(resumed) if grant["slot_index"] >= 4]
    assert later, "nothing was granted after the checkpoint"
    by_slot: dict[int, dict[str, int]] = {}
    for grant in later:
        by_slot.setdefault(grant["slot_index"], {})[grant["node_id"]] = grant["prb_count"]
    assert by_slot and all(blocks == {"ue-east": 1, "ue-west": 1} for blocks in by_slot.values())
    events_before = len(saved.collect_trace_events())
    records_before = len(saved.collect_results().packet_records)
    assert (
        list(resumed.collect_trace_events()) == list(whole.collect_trace_events())[events_before:]
    )
    assert (
        list(resumed.collect_results().packet_records)
        == list(whole.collect_results().packet_records)[records_before:]
    )
    assert_resumed_metrics(
        whole.collect_results().metrics_summary, resumed.collect_results().metrics_summary
    )


def test_a_terminal_in_no_beam_of_a_satellite_is_granted_none_of_its_blocks() -> None:
    """A satellite's beams carry what it sends: a terminal standing in none of them is given no
    blocks, and the blocks of its link's beam go to no one else."""
    adapter = prepared(beam_cell_scenario(west_m=-300_000.0))  # far outside the footprint

    adapter.step_until(0.2)

    grants = [
        event.payload
        for event in adapter.collect_trace_events()
        if event.event_kind == "prb_allocation"
    ]
    assert grants and {grant["node_id"] for grant in grants} == {"ue-east"}
    results = adapter.collect_results()
    delivered = {record.dst_node_id for record in results.packet_records if record.delivered_hop}
    assert delivered == {"ue-east"}


# ---------------------------------------------------------------------------
# A link the beams do not carry
# ---------------------------------------------------------------------------


def ofdma_interface(
    interface_id: str, band: tuple[float, float], *, tx_power_dbm: float = 20.0
) -> RadioInterfaceSpec:
    """A Radio Interface scheduling ``mac.prb_ofdma.v1`` with a budget of one block to a slot."""
    return interface(
        interface_id,
        band,
        tx_power_dbm=tx_power_dbm,
        stack="mac.prb_ofdma.v1",
        stack_params={"total_prbs": 1},
    )


def grants_by_slot(adapter: ReferenceDiscreteEventAdapter) -> dict[int, dict[str, int]]:
    """The blocks each slot granted, by the node they were granted to."""
    by_slot: dict[int, dict[str, int]] = {}
    for event in adapter.collect_trace_events():
        if event.event_kind == "prb_allocation":
            grant = event.payload
            by_slot.setdefault(grant["slot_index"], {})[grant["node_id"]] = grant["prb_count"]
    return by_slot


def test_a_satellite_grants_blocks_on_its_feeder_link_wherever_its_feeder_station_stands() -> None:
    """A satellite's beams carry its service links, and say where a terminal stands. Its feeder
    link is not theirs: the beams are laid out for the service band, and a ``Feeder Station`` may
    stand far outside them while the satellite is high over it. The station is sent its packets in
    every slot, as the terminal under the central beam is, though it stands in none of the beams;
    and the feeder interface, which carries no service link, has the one budget of a cell, which
    its view counts."""
    builder = ScenarioBuilder("feeder-cells", duration_s=0.2)
    builder.with_propagation("prop.log_distance.v1", exponent=1.0)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile("feeder-station", NodeRole.GATEWAY, interface("rf0", KA_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            ofdma_interface("service", S_BAND),
            # A feeder link is sent with power to spare: the feeder band loses 20 dB more than
            # the service band over the same path, and the test is about the blocks, not the
            # channel.
            ofdma_interface("feeder", KA_BAND, tx_power_dbm=40.0),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    # Three hundred kilometres east of the park: outside every beam of a footprint about a hundred
    # kilometres across, with the satellite at the zenith of the park.
    builder.with_node("gateway", "feeder-station", position=(300_000.0, 0.0, 20.0))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("sat-1", "service", "ue", "rf0", link_id="down-ue", role=LinkRole.SERVICE)
    builder.with_link(
        "sat-1", "feeder", "gateway", "rf0", link_id="down-feeder", role=LinkRole.FEEDER
    )
    builder.with_flow("to-ue", "sat-1", "ue", rate_pps=1000.0, packet_size_bytes=64, mcs=0)
    builder.with_flow(
        "to-gateway", "sat-1", "gateway", rate_pps=1000.0, packet_size_bytes=64, mcs=0
    )
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
    adapter = prepared(spec)

    adapter.step_until(0.2)

    by_slot = grants_by_slot(adapter)
    assert by_slot[4] == {"ue": 1, "gateway": 1}
    assert by_slot[6] == {"ue": 1, "gateway": 1}
    view = adapter.snapshot_views(["iface:sat-1:feeder"])["iface:sat-1:feeder"]
    assert view.extra["prb_total"] == 1  # one cell: no beam serves the feeder link
    assert view.extra["prb_used"] == 1
    results = adapter.collect_results()
    delivered = {record.dst_node_id for record in results.packet_records if record.delivered_hop}
    assert delivered == {"ue", "gateway"}
    # The Feeder Station is no terminal of the constellation: the run measures the service of the
    # terminal alone, and does not report the station, whose link the beams do not carry, as a
    # terminal without service.
    assert [record.node_id for record in results.terminal_service] == ["ue"]


def test_a_link_between_two_satellites_is_granted_blocks_from_the_interface_s_own_cell() -> None:
    """No node on the ground stands at the far end of an ``Inter-Satellite Link``, so no beam says
    where that end is. The link is granted blocks from the interface's one cell, and the interface
    counts that one budget.

    The link is one of the grid (ADR-0015; Q44): the constellation is regenerative and declares its
    links, and the two satellites are neighbours in one plane of its shell, in sight of one
    another."""
    builder = ScenarioBuilder("inter-satellite-cells", duration_s=0.2)
    builder.with_propagation("prop.log_distance.v1", exponent=1.0)
    builder.with_profiles(
        profile(
            "satellite",
            NodeRole.SATELLITE,
            ofdma_interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.nodes["sat-1"] = satellite_node("sat-1", satellite_index=0)
    builder.nodes["sat-2"] = satellite_node("sat-2", satellite_index=1)
    builder.with_link(
        "sat-1",
        "service",
        "sat-2",
        "service",
        link_id="inter",
        role=LinkRole.INTER_SATELLITE,
    )
    builder.with_flow("to-sat-2", "sat-1", "sat-2", rate_pps=1000.0, packet_size_bytes=64, mcs=0)
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
    sky = grid_constellation(satellites_per_plane=22)
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={(sky.constellation_id, sky.version): sky},
    )
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)

    adapter.step_until(0.2)

    by_slot = grants_by_slot(adapter)
    assert by_slot[4] == {"sat-2": 1}
    assert by_slot[6] == {"sat-2": 1}
    view = adapter.snapshot_views(["iface:sat-1:service"])["iface:sat-1:service"]
    assert view.extra["prb_total"] == 1


# ---------------------------------------------------------------------------
# The uplink of a terminal, and a satellite of one beam
# ---------------------------------------------------------------------------


def uplink_scenario(
    terminals: dict[str, float],
    *,
    duration_s: float = 0.2,
    rate_pps: float = 1000.0,
    start_s: float = 0.0,
) -> ScenarioSpec:
    """Terminals sending packets up to one satellite at the zenith of the park, from Radio
    Interfaces that schedule ``mac.prb_ofdma.v1``: each stands ``value`` metres east of the park,
    under its key, and sends ``rate_pps`` packets a second over its own ``Service Link``, the first
    at ``start_s``.

    The satellite carries a ``Transparent Payload``, which is no destination: what a terminal sends
    it goes on over its ``Feeder Link`` to the gateway at the park, and is judged there, once, with
    the delay of the two legs (ADR-0015, "Delay and Doppler"). Before the delay of propagation a
    stream ended at the satellite and was judged there; now such a stream is ``NO_ROUTE``, so the
    streams here end at the gateway. The channel is the channel of TR 38.811 over the narrow
    service band, at the powers with which the bent pipe closes, heard by the gateway's dish
    (:func:`test_satellite.support.feeder_downlink`)."""
    builder = ScenarioBuilder("uplink-cells", duration_s=duration_s)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        profile(
            "terminal",
            NodeRole.TERMINAL,
            ofdma_interface("rf0", NARROW_SERVICE_BAND, tx_power_dbm=BENT_PIPE_POWER_DBM),
        ),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", NARROW_SERVICE_BAND, tx_power_dbm=BENT_PIPE_POWER_DBM),
            feeder_interface(),
            mobility="mob.orbit.v1",
        ),
    )
    for node_id, east_m in terminals.items():
        builder.with_node(node_id, "terminal", position=(east_m, 0.0, 1.5))
        builder.with_link(
            node_id, "rf0", "sat-1", "service", link_id=f"up-{node_id}", role=LinkRole.SERVICE
        )
        builder.with_flow(
            f"from-{node_id}",
            node_id,
            "gw",
            rate_pps=rate_pps,
            packet_size_bytes=64,
            mcs=0,
            start_s=start_s,
        )
    builder.nodes["sat-1"] = satellite_node()
    feeder_downlink(builder)
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def test_a_terminal_in_no_beam_of_its_satellite_is_granted_no_blocks_for_its_uplink() -> None:
    """The beams of a satellite carry its service links both ways. A terminal is granted blocks
    for its uplink only while one of its satellite's beams holds it: the terminal under the central
    beam of a satellite at the zenith is sent in every slot, and the one three hundred kilometres
    away — in sight of the satellite, outside every beam — is granted no block in any slot. Its
    packets wait at the terminal, and none is dropped: the run's record of it says that it had no
    second of service, as before, and that no packet of its stream was delivered. Before, its uplink
    was granted blocks from the one cell of its own interface while the same seconds were counted
    as seconds without service.

    The stream of the terminal under the beam is delivered at the gateway its satellite forwards
    it to, and dated by its arrival there: the end of its airtime moved by the delay of the service
    link and of the feeder link together, which is about 3.7 ms for a satellite at the zenith.
    Before the delay of propagation the stream ended at the satellite and its packets were dated at
    the end of their airtime alone."""
    adapter = prepared(uplink_scenario({"ue-near": 0.0, "ue-far": 300_000.0}))

    adapter.step_until(0.2)

    by_slot = grants_by_slot(adapter)
    assert by_slot[4] == {"ue-near": 1}
    assert by_slot[6] == {"ue-near": 1}
    assert {node for blocks in by_slot.values() for node in blocks} == {"ue-near"}
    results = adapter.collect_results()
    delivered_from = {
        record.src_node_id for record in results.packet_records if record.delivered_hop
    }
    assert delivered_from == {"ue-near"}
    assert {record.dst_node_id for record in results.packet_records if record.delivered_hop} == {
        "gw"
    }
    first = next(record for record in results.packet_records if record.delivered_hop)
    airtime_s = PhyConfig().airtime_s(64, 0)
    assert first.sim_time_s == pytest.approx(
        airtime_s + 2.0 * 550_000.0 / SPEED_OF_LIGHT_MPS, abs=1e-3
    )
    assert first.sim_time_s > airtime_s
    far = {record.node_id: record for record in results.terminal_service}["ue-far"]
    assert far.packets_sent > 0
    assert far.packets_delivered == 0
    assert far.served_s == pytest.approx(0.0)
    assert far.no_service_s == pytest.approx(0.2)
    # Every packet it generated is still waiting at its interface.
    waiting = adapter.snapshot_views(["node:ue-far"])["node:ue-far"].queue_depth
    assert waiting == far.packets_sent
    # The gateway is no terminal of the constellation: it is joined by a Feeder Link, and the run
    # measures the two terminals alone.
    assert {record.node_id for record in results.terminal_service} == {"ue-far", "ue-near"}


def test_a_terminal_is_granted_uplink_blocks_only_while_a_beam_of_its_satellite_holds_it() -> None:
    """The satellite of the sweep stays in sight of the terminal for the whole run, and its beams
    pass over it once. The terminal's uplink is granted blocks in that passage alone: every grant
    is made at an instant at which, by the mathematics of orbits and the layout of the beams, a
    beam holds the terminal — by nothing of the engine — and the grants run from the sampling
    instant at which the beams first hold it to the one after they last do. The packets the
    terminal sent before the beams reached it arrive only after they have: each is dated at the
    gateway by its arrival, the end of its airtime moved by the delay of the two legs."""
    constellation = orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG)
    spec = uplink_scenario({"ue": TERMINAL_EAST_M}, duration_s=SWEEP_DURATION_S, rate_pps=200.0)
    adapter = prepared(spec, constellation)

    adapter.step_until(SWEEP_DURATION_S)

    east, _, up = local_axes(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG)
    place = ground_position_m(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG) + TERMINAL_EAST_M * east
    place = place + 1.5 * up
    grants = [
        event for event in adapter.collect_trace_events() if event.event_kind == "prb_allocation"
    ]
    assert grants
    assert all(
        beam_index_by_the_orbits(constellation, "polar", 0, 0, place, grant.sim_time_s) is not None
        for grant in grants
    )
    # The engine samples the terminal at every refresh of the coupling, 0.1 s apart, and the run's
    # time from each sample to the next is taken as the terminal stood at the sample.
    refresh_s = 0.1
    held = [
        step * refresh_s
        for step in range(round(SWEEP_DURATION_S / refresh_s))
        if beam_index_by_the_orbits(constellation, "polar", 0, 0, place, step * refresh_s)
        is not None
    ]
    first_s, last_s = held[0], held[-1] + refresh_s
    assert first_s == pytest.approx(1.0, abs=1.5)  # the passage the tests of service describe
    assert last_s == pytest.approx(24.0, abs=1.5)
    assert min(grant.sim_time_s for grant in grants) == pytest.approx(first_s, abs=refresh_s)
    assert max(grant.sim_time_s for grant in grants) == pytest.approx(last_s, abs=refresh_s)
    delivered_at = [
        record.sim_time_s
        for record in adapter.collect_results().packet_records
        if record.delivered_hop
    ]
    assert delivered_at
    assert min(delivered_at) >= held[0]


def planned_slots_of(adapter: ReferenceDiscreteEventAdapter, path: Path) -> dict[str, int]:
    """How many slots each interface scheduling ``mac.prb_ofdma.v1`` has planned, as a checkpoint
    of the run says."""
    _, digest = adapter.save_checkpoint(path)
    interfaces = read_checkpoint(path, digest).state["interfaces"]
    return {
        target: fields["prb"]["planned_slots"]
        for target, fields in interfaces
        if "prb" in fields and fields["prb"]["planned_slots"] > 0
    }


def test_a_slot_that_opens_on_an_empty_queue_is_the_last_one_an_interface_plans(
    tmp_path: Path,
) -> None:
    """A slot is armed while a packet waits, and the packet can leave the queue before its slot:
    here a change of the terminal's route, taking effect at the frame boundary just before the
    slot, leaves it with no route, and the packet is dropped. The slot then opens on an empty
    queue. That is the last slot the interface plans — as it was before a node's packets could
    wait for a beam — and not the first of one empty plan for every slot to the end of the run:
    nothing waits, and a plan over nothing is time spent for nothing. The terminal's stream sends
    one packet, bound for the gateway its satellite forwards to, which is recorded as stopped by
    an override naming a satellite it is not linked to; a checkpoint at the end of the run counts
    the slots planned. The override is keyed by the packet's destination, which is the gateway and
    not the satellite: before the delay of propagation the stream ended at the satellite."""
    spec = uplink_scenario({"ue": 0.0}, duration_s=0.2, rate_pps=5.0, start_s=0.0095)
    adapter = prepared(spec)

    adapter.step_until(0.0095)  # the packet waits; the slot armed for it opens at 0.010 s
    assert adapter.snapshot_views(["node:ue"])["node:ue"].queue_depth == 1
    adapter.apply_knob_commit(
        knob_commit(
            "node:ue",
            "routing.next_hop",
            {"dst_node_id": "gw", "next_hop_node_id": "sat-2", "reason": "the route changed"},
            apply_at_s=0.0095,  # takes effect at the frame boundary of 0.010 s, before the slot
        )
    )
    adapter.step_until(spec.duration_s)

    assert adapter.snapshot_views(["node:ue"])["node:ue"].queue_depth == 0
    reasons = [record.failure_reason for record in adapter.collect_results().packet_records]
    assert reasons == [FailureReasonCode.UNREGISTERED]  # the terminal is linked to sat-1 alone
    assert planned_slots_of(adapter, tmp_path / "end.json") == {"iface:ue:rf0": 1}


def test_a_satellite_of_one_beam_grants_blocks_only_within_that_beam() -> None:
    """A constellation may give its satellites one beam. The satellite's interface then has the one
    budget of one cell, and its blocks go only within that beam, as the blocks of a satellite of
    nineteen beams go only within theirs: of two terminals, the one ten kilometres from the point
    beneath the satellite is sent to, and the one 27.5 km east of it, outside the beam by the
    layout of TR 38.821, is granted nothing."""
    sky = orbiting_constellation().model_copy(update={"beam_count": 1})
    east, _, up = local_axes(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG)
    origin = ground_position_m(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG) + 1.5 * up
    inside = origin - 10_000.0 * east
    outside = origin + 27_500.0 * east
    assert beam_index_by_the_orbits(sky, "polar", 0, 0, inside, 0.0) == 0
    assert beam_index_by_the_orbits(sky, "polar", 0, 0, outside, 0.0) is None

    adapter = prepared(beam_cell_scenario(west_m=-10_000.0), sky)

    adapter.step_until(0.2)

    grants = [
        event.payload
        for event in adapter.collect_trace_events()
        if event.event_kind == "prb_allocation"
    ]
    assert grants and {grant["node_id"] for grant in grants} == {"ue-west"}


def one_beam_channel_scenario() -> ScenarioSpec:
    """One satellite at the zenith of the park and two terminals it is linked to, ten kilometres
    west of the point beneath it and 27.5 km east of it, under the channel of TR 38.811."""
    builder = ScenarioBuilder("one-beam-channel", duration_s=0.1)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue-west", "terminal", position=(-10_000.0, 0.0, 1.5))
    builder.with_node("ue-east", "terminal", position=(27_500.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link(
        "sat-1", "service", "ue-west", "rf0", link_id="down-west", role=LinkRole.SERVICE
    )
    builder.with_link(
        "sat-1", "service", "ue-east", "rf0", link_id="down-east", role=LinkRole.SERVICE
    )
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def test_the_channel_that_judges_a_packet_takes_the_beams_the_constellation_names() -> None:
    """The beams that say where a grant goes are the constellation's, and so are the beams whose
    loss and gain judge a packet under the channel of TR 38.811: the two are one antenna. Of two
    terminals of a satellite at the zenith, one ten kilometres from the point beneath it and the
    other 27.5 km east of it, the first stands in the central beam and the second outside it by the
    layout of one beam, and inside it by the layout of nineteen. Under a constellation of one beam
    the terminal's view gives the first a beam and the second none, and the satellite's downlink
    couples into the first alone — the pair with the second is no candidate of the coupling; under
    one of nineteen the view gives both a beam and the downlink couples into both. Before the two
    parts of the line met, the channel read Set 1 and nineteen beams whatever the constellation
    said: a constellation of one beam granted a terminal no blocks by a beam the channel carried."""
    satellite = "iface:sat-1:service"

    def downlinks_and_held(beam_count: int) -> tuple[set[str], set[str]]:
        """``(the interfaces the satellite's downlink couples into, the nodes its beams hold)``,
        by the channel and by the geometry, under a constellation of ``beam_count`` beams."""
        sky = orbiting_constellation().model_copy(update={"beam_count": beam_count})
        adapter = prepared(one_beam_channel_scenario(), sky)
        downlinks = {edge.dst_id for edge in adapter.coupling_edges() if edge.src_id == satellite}
        views = adapter.snapshot_views(["node:ue-west", "node:ue-east"])
        held = {
            node_id
            for node_id, view in views.items()
            if view.extra["satellite_beam_index"].get("sat-1") is not None
        }
        return downlinks, held

    assert downlinks_and_held(1) == ({"iface:ue-west:rf0"}, {"node:ue-west"})
    assert downlinks_and_held(19) == (
        {"iface:ue-west:rf0", "iface:ue-east:rf0"},
        {"node:ue-west", "node:ue-east"},
    )


# ---------------------------------------------------------------------------
# The far side of the Earth
# ---------------------------------------------------------------------------

#: The antipode of the park: where a terminal has the satellite that stands over the park on the
#: other side of the Earth.
ANTIPODE = GroundOrigin(latitude_deg=-30.0, longitude_deg=-60.0)


def test_a_terminal_on_the_far_side_of_the_earth_stands_in_no_beam_of_the_satellite() -> None:
    """A ray sent straight down from a satellite passes through the Earth and comes out at the
    antipode of the point beneath it. A terminal standing there has the satellite on the other
    side of the Earth: at the nadir as it sees it, in none of its beams, and receiving nothing
    from it."""
    spec = sweep_scenario().model_copy(update={"ground_origin": ANTIPODE})
    adapter = prepared(spec)

    view = ue_view(adapter)
    assert view.extra["satellite_elevation_deg"]["sat-1"] == pytest.approx(-90.0, abs=0.1)
    assert view.extra["satellite_visible"]["sat-1"] is False
    assert "sat-1" not in view.extra["satellite_beam_index"]
    assert "sat-1" not in view.extra["satellite_rx_power_dbm"]


def test_a_satellite_grants_no_blocks_to_a_terminal_on_the_far_side_of_the_earth() -> None:
    """The blocks of a satellite go only where its beams reach. With both of its terminals on the
    far side of the Earth it grants no block in any slot, and nothing is delivered."""
    spec = beam_cell_scenario().model_copy(update={"ground_origin": ANTIPODE})
    adapter = prepared(spec)

    adapter.step_until(0.2)

    kinds = {event.event_kind for event in adapter.collect_trace_events()}
    assert "prb_allocation" not in kinds
    results = adapter.collect_results()
    assert not {record.dst_node_id for record in results.packet_records if record.delivered_hop}


# ---------------------------------------------------------------------------
# A satellite's beams and a station's uplink grants, in one engine
# ---------------------------------------------------------------------------

#: The band of the ground cell of the test below: apart from the satellite's S band, so that
#: neither cell is heard in the other and the test is about blocks alone.
GROUND_BAND = (5.9e9, 20e6)
#: The station of that cell grants its uplink by ``mac.ul_grant.v1`` in a slot of 1 ms and 50
#: blocks; a 64-byte packet at MCS 0 takes 36 of them, so a slot holds one such packet.
UL_GRANT = "mac.ul_grant.v1"
STATION_PARAMS = {"scheduler": "rr", "total_prbs": 50, "slot_duration_s": 0.001}
BLOCKS_PER_UPLINK_PACKET = 36


def beams_and_grants_scenario() -> ScenarioSpec:
    """One satellite scheduling its downlink over two terminals in two of its beams, as in
    :func:`beam_cell_scenario`, and beside it on the ground a station that grants its uplink to two
    terminals, as in the tests of ``mac.ul_grant.v1``: each of the four streams is backlogged, so
    every slot of both schedulers has something to grant."""
    builder = ScenarioBuilder("beams-and-grants", duration_s=0.1)
    builder.with_propagation("prop.log_distance.v1", exponent=1.0)
    builder.with_profiles(
        profile("beam-terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            ofdma_interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
        profile(
            "granted-terminal",
            NodeRole.TERMINAL,
            interface("rf0", GROUND_BAND, stack=UL_GRANT, stack_params={}),
        ),
        profile(
            "granting-station",
            NodeRole.GATEWAY,
            interface("rf0", GROUND_BAND, stack=UL_GRANT, stack_params=STATION_PARAMS),
        ),
    )
    builder.with_node("sat-ue-east", "beam-terminal", position=(27_500.0, 0.0, 1.5))
    builder.with_node("sat-ue-west", "beam-terminal", position=(-27_500.0, 0.0, 1.5))
    builder.with_node("bs", "granting-station", position=(0.0, 0.0, 20.0))
    for terminal, position in (("ue-a", (30.0, 0.0, 1.5)), ("ue-b", (0.0, 150.0, 1.5))):
        builder.with_node(terminal, "granted-terminal", position=position)
        builder.with_link(terminal, "rf0", "bs", "rf0", link_id=f"{terminal}-up")
        builder.with_flow(
            f"{terminal}-up", terminal, "bs", rate_pps=4000.0, packet_size_bytes=64, mcs=0
        )
    builder.nodes["sat-1"] = satellite_node()
    for terminal in ("sat-ue-east", "sat-ue-west"):
        builder.with_link(
            "sat-1", "service", terminal, "rf0", link_id=f"down-{terminal}", role=LinkRole.SERVICE
        )
        builder.with_flow(
            f"to-{terminal}", "sat-1", terminal, rate_pps=1000.0, packet_size_bytes=64, mcs=0
        )
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def test_a_satellite_s_beams_and_a_station_s_uplink_grants_each_hold_beside_the_other() -> None:
    """The grant says who sends and in which slot; the beam says from which budget of blocks the
    grant is paid. In one engine the satellite pays each of its two downlinks from the budget of
    the beam that holds its terminal — a block to each in every slot, each from the first block of
    its own budget — while the station on the ground pays the uplinks it grants from the one budget
    of its interface: a packet of 36 blocks to one terminal in each slot, the two in turn. The
    views of the same instant count the satellite's blocks as those of all its 19 beams and the
    station's as the 50 of its one cell, and every packet of the four streams is delivered."""
    adapter = prepared(beams_and_grants_scenario())

    adapter.step_until(0.1)

    grants: dict[str, list[dict[str, Any]]] = {}
    for event in adapter.collect_trace_events():
        if event.event_kind == "prb_allocation":
            grants.setdefault(event.target_id, []).append(event.payload)
    assert set(grants) == {"iface:sat-1:service", "iface:bs:rf0"}

    satellite = grants["iface:sat-1:service"]
    by_slot: dict[int, dict[str, int]] = {}
    for grant in satellite:
        by_slot.setdefault(grant["slot_index"], {})[grant["node_id"]] = grant["prb_count"]
    assert by_slot[2] == {"sat-ue-east": 1, "sat-ue-west": 1}
    assert by_slot[4] == {"sat-ue-east": 1, "sat-ue-west": 1}
    assert {grant["link_direction"] for grant in satellite} == {"downlink"}
    # Two budgets: neither terminal's block begins where the other's ends.
    assert {grant["start_prb"] for grant in satellite} == {0}

    station = grants["iface:bs:rf0"]
    assert {grant["link_direction"] for grant in station} == {"uplink"}
    assert {grant["prb_count"] for grant in station} == {BLOCKS_PER_UPLINK_PACKET}
    assert {grant["start_prb"] for grant in station} == {0}  # one budget: the slot's first block
    station_slots = {grant["slot_index"] for grant in station}
    per_slot = [sum(grant["slot_index"] == slot for grant in station) for slot in station_slots]
    assert per_slot and set(per_slot) == {1}  # one packet of 36 blocks fits in 50
    order = [grant["node_id"] for grant in station]
    assert set(order) == {"ue-a", "ue-b"}
    assert abs(order.count("ue-a") - order.count("ue-b")) <= 1  # the two terminals in turn

    views = adapter.snapshot_views(
        ["iface:sat-1:service", "iface:bs:rf0", "iface:ue-a:rf0", "iface:sat-ue-east:rf0"]
    )
    assert views["iface:sat-1:service"].extra["prb_total"] == 19  # the blocks of all its beams
    assert views["iface:sat-1:service"].extra["prb_used"] == 2
    assert views["iface:bs:rf0"].extra["prb_total"] == 50  # the one budget of its interface
    assert views["iface:bs:rf0"].extra["prb_used"] == BLOCKS_PER_UPLINK_PACKET
    # A terminal has no blocks of its own, whether a beam carries its link or it waits for a grant.
    assert views["iface:ue-a:rf0"].extra["prb_total"] == 0
    assert views["iface:sat-ue-east:rf0"].extra["prb_total"] == 0

    results = adapter.collect_results()
    delivered = {record.dst_node_id for record in results.packet_records if record.delivered_hop}
    assert delivered == {"sat-ue-east", "sat-ue-west", "bs"}
