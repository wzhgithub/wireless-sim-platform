"""The first validation experiment of the satellite line: ``leo_single_pass.yaml``.

One terminal at the assumed place of the park, and one pass of a satellite of the shell at 550 km,
run through the ``wsim`` command line the way its README tells a newcomer to. The run writes the
curves of elevation, slant range, one-way delay and ``Carrier Doppler Shift`` against time into its
event trace, and the gateway serves them as the curves of the run.

The curves are checked where the figures of 3GPP and the geometry fix them (ADR-0015, "What
counts as checked"; Q35, Q49):

* the delay is least at the zenith, and within one percent of 2 ms for a satellite at 600 km —
  the orbit is run at that altitude too, beside the 550 km the experiment ships with;
* at the elevation of 10° the delay is what the slant range gives there, within one percent of the
  6.440 ms TR 38.811 Table 5.3.4.1-1 prints for 600 km;
* the ``Carrier Doppler Shift`` crosses zero at the closest approach, and takes its largest
  magnitude among the visible samples at the lowest elevation;
* the elevation is greatest at the closest approach.

A run made twice with one seed writes the same curves. Nothing here reads a clock: the budget of
running time and memory the experiment was given is measured by hand and reported, not asserted.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from wsim.cli.common import load_scenario
from wsim.compiler import compile_scenario
from wsim.contracts import RunManifest, sha256_canonical
from wsim.contracts.constellation import OrbitalShell
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.orbits import slant_range_m_at_elevation
from wsim.runtime.trace import read_event_trace_parquet, trace_uri
from wsim.store import SqliteArtifactStore

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "scenarios_examples" / "leo_single_pass.yaml"
SPEED_OF_LIGHT_MPS = 299_792_458.0
ALTITUDE_M = 550_000.0
GEOMETRY_EVENT = "satellite_geometry"


# ---------------------------------------------------------------------------
# Reading the curves
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """The experiment run twice from the command line, with one seed, into one store."""
    from wsim.cli.main import app

    runner = CliRunner()
    store_root = tmp_path_factory.mktemp("leo-store") / "authority"
    manifests = [
        RunManifest.model_validate(
            json.loads(
                runner.invoke(
                    app, ["run", str(SCENARIO), "--store-root", str(store_root), "--json"]
                ).stdout
            )
        )
        for _ in range(2)
    ]
    yield {"store_root": store_root, "manifests": manifests}


def curves_of(store_root: Path, manifest: RunManifest) -> list[dict[str, Any]]:
    """The geometry samples of the run, as the store holds them, in time order."""
    with SqliteArtifactStore(store_root) as store:
        digest = manifest.artifact_checksums["event_trace"]
        path = store.verify_file_sha256(trace_uri("event_trace", digest), digest)
        events = read_event_trace_parquet(path)
    traced = [event for event in events if event.event_kind == GEOMETRY_EVENT]
    return [
        {"sim_time_s": event.sim_time_s, **event.payload}
        for event in sorted(traced, key=lambda event: event.sim_time_s)
    ]


def column(samples: list[dict[str, Any]], name: str) -> list[float]:
    return [float(sample[name]) for sample in samples]


def visible(samples: list[dict[str, Any]]) -> list[int]:
    return [index for index, sample in enumerate(samples) if sample["visible"]]


# ---------------------------------------------------------------------------
# Through the command line
# ---------------------------------------------------------------------------


def test_the_experiment_is_a_scenario_of_the_park_and_the_shell_at_550_km() -> None:
    spec = load_scenario(SCENARIO)

    assert spec.constellation_ref == "starlink-gen1@1.0.0"
    assert spec.ground_origin is not None
    assert (spec.ground_origin.latitude_deg, spec.ground_origin.longitude_deg) == (30.0, 120.0)
    assert spec.traffic_flows == {}
    assert {node.profile_id for node in spec.nodes.values()} == {"terminal", "satellite"}
    orbit = spec.nodes["sat-1"].orbit
    assert orbit is not None and orbit.shell_id == "shell-550-53"
    assert {link.link_role.value for link in spec.logical_links.values()} == {"service"}


def test_the_experiment_runs_from_the_command_line_and_names_its_constellation(runs: Any) -> None:
    first, again = runs["manifests"]

    assert first.runner_state.value == "succeeded"
    assert first.constellation_ref == "starlink-gen1@1.0.0"
    assert first.scenario_id == "leo-single-pass"
    assert first.metrics_summary.total_e2e_packets_sent == 0
    assert again.run_id == first.run_id
    assert again.artifact_checksums == first.artifact_checksums


def test_a_run_made_twice_with_one_seed_writes_the_same_curves(runs: Any) -> None:
    first, again = runs["manifests"]

    assert curves_of(runs["store_root"], again) == curves_of(runs["store_root"], first)
    assert sha256_canonical(curves_of(runs["store_root"], first)) == sha256_canonical(
        curves_of(runs["store_root"], again)
    )


def test_the_curves_run_from_before_the_rise_to_after_the_setting_at_a_tenth_of_a_second(
    runs: Any,
) -> None:
    samples = curves_of(runs["store_root"], runs["manifests"][0])

    assert samples[0]["sim_time_s"] == 0.0
    assert samples[-1]["sim_time_s"] == pytest.approx(1399.9, abs=0.2)
    steps = {
        round(later["sim_time_s"] - earlier["sim_time_s"], 6)
        for earlier, later in zip(samples, samples[1:], strict=False)
    }
    assert steps == {0.1}
    assert {sample["satellite_node_id"] for sample in samples} == {"sat-1"}
    assert samples[0]["visible"] is False and samples[-1]["visible"] is False
    assert any(sample["visible"] for sample in samples)


# ---------------------------------------------------------------------------
# Where the figures of 3GPP and the geometry fix the curves
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def samples(runs: Any) -> list[dict[str, Any]]:
    return curves_of(runs["store_root"], runs["manifests"][0])


def test_the_elevation_is_greatest_at_the_closest_approach(samples: list[dict[str, Any]]) -> None:
    elevation = column(samples, "elevation_deg")
    slant_range = column(samples, "slant_range_m")

    closest = slant_range.index(min(slant_range))
    assert elevation.index(max(elevation)) == closest
    assert max(elevation) == pytest.approx(87.9, abs=0.1)


def test_the_delay_is_least_at_the_zenith_and_within_one_percent_of_the_altitude_over_c(
    samples: list[dict[str, Any]],
) -> None:
    """Over the park the pass reaches 88 degrees, not the zenith itself; the least delay is at that
    greatest elevation, and within one percent of what the altitude alone gives."""
    delay = column(samples, "one_way_delay_s")
    elevation = column(samples, "elevation_deg")

    least = delay.index(min(delay))
    assert least == elevation.index(max(elevation))
    assert min(delay) == pytest.approx(ALTITUDE_M / SPEED_OF_LIGHT_MPS, rel=0.01)


def test_a_satellite_at_600_km_has_a_delay_within_one_percent_of_2_ms_at_the_zenith() -> None:
    """The figure of TR 38.811 Table 5.3.4.1-1 for 600 km at the zenith: 2 ms. The experiment's own
    satellite, lifted from 550 km to 600 km under the constellation's name, gives it."""
    from presets_examples.constellations import build_starlink_gen1_constellation

    spec = load_scenario(SCENARIO)
    sky = build_starlink_gen1_constellation()
    shells = list(sky.shells)
    shells[0] = OrbitalShell.model_validate({**shells[0].model_dump(), "altitude_km": 600.0})
    lifted = sky.model_copy(update={"shells": tuple(shells)})
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={("starlink-gen1", "1.0.0"): lifted},
    )
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    adapter.step_until(spec.duration_s)

    delays = [
        event.payload["one_way_delay_s"]
        for event in adapter.collect_trace_events()
        if event.event_kind == GEOMETRY_EVENT
    ]

    assert min(delays) * 1000.0 == pytest.approx(2.0, rel=0.01)


def test_at_ten_degrees_of_elevation_the_delay_is_what_the_slant_range_gives(
    samples: list[dict[str, Any]],
) -> None:
    """TR 38.811 Table 5.3.4.1-1 gives the slant range and the delay at 10° for a terminal: the
    first and the last visible samples stand at that elevation, and their delay is the range there
    over the speed of light."""
    seen = visible(samples)
    for index in (seen[0], seen[-1]):
        elevation = samples[index]["elevation_deg"]
        assert elevation == pytest.approx(10.0, abs=0.05)
        expected_m = slant_range_m_at_elevation(ALTITUDE_M, elevation)
        assert samples[index]["slant_range_m"] == pytest.approx(expected_m, rel=1e-5)
        assert samples[index]["one_way_delay_s"] == pytest.approx(
            expected_m / SPEED_OF_LIGHT_MPS, rel=1e-5
        )


def test_at_ten_degrees_a_satellite_at_600_km_gives_the_delay_of_3gpp() -> None:
    """The 6.440 ms TR 38.811 Table 5.3.4.1-1 prints for a terminal at 10° under a satellite at
    600 km, to one percent."""
    from presets_examples.constellations import build_starlink_gen1_constellation

    spec = load_scenario(SCENARIO)
    sky = build_starlink_gen1_constellation()
    shells = list(sky.shells)
    shells[0] = OrbitalShell.model_validate({**shells[0].model_dump(), "altitude_km": 600.0})
    lifted = sky.model_copy(update={"shells": tuple(shells)})
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(
        compile_scenario(
            spec,
            reference_capability_manifest(),
            constellations={("starlink-gen1", "1.0.0"): lifted},
        ),
        {},
        spec.base_seed,
    )
    adapter.step_until(spec.duration_s)
    traced = [
        event.payload
        for event in adapter.collect_trace_events()
        if event.event_kind == GEOMETRY_EVENT
    ]

    delays = [payload["one_way_delay_s"] for payload in traced if payload["visible"]]
    assert max(delays) * 1000.0 == pytest.approx(6.440, rel=0.01)


def test_the_doppler_shift_crosses_zero_at_the_closest_approach(
    samples: list[dict[str, Any]],
) -> None:
    shift = column(samples, "carrier_doppler_shift_hz")
    slant_range = column(samples, "slant_range_m")

    assert shift[0] > 0.0 > shift[-1]
    crossings = [index for index in range(1, len(shift)) if shift[index - 1] > 0.0 >= shift[index]]
    assert len(crossings) == 1
    # Within one sample of the least range: the shift stands at zero exactly where the range stops
    # closing, and a sample falls either side of that instant.
    assert abs(crossings[0] - slant_range.index(min(slant_range))) <= 1


def test_the_doppler_shift_takes_its_largest_magnitude_at_the_lowest_elevation(
    samples: list[dict[str, Any]],
) -> None:
    """Among the samples the terminal can use, the shift is loudest where the satellite is lowest,
    at the rise and at the setting, and falls to nothing at the closest approach on either side."""
    seen = visible(samples)
    elevation = column(samples, "elevation_deg")
    shift = column(samples, "carrier_doppler_shift_hz")

    loudest = max(seen, key=lambda index: abs(shift[index]))
    lowest = min(seen, key=lambda index: elevation[index])
    assert loudest in (seen[0], seen[-1])
    assert elevation[loudest] == pytest.approx(elevation[lowest], abs=0.05)
    assert abs(shift[loudest]) > 200_000.0  # a 12 GHz carrier under a satellite at 550 km

    closest = column(samples, "slant_range_m").index(min(column(samples, "slant_range_m")))
    rising = [abs(shift[index]) for index in seen if index < closest]
    setting = [abs(shift[index]) for index in seen if index > closest]
    assert rising == sorted(rising, reverse=True)
    assert setting == sorted(setting)
    assert min(rising) < 1_000.0 and min(setting) < 1_000.0


def test_the_curves_agree_with_the_mathematics_of_orbits_sample_by_sample(
    samples: list[dict[str, Any]],
) -> None:
    """Every sample is the closed form of the orbit: the range is the altitude over the angle
    between the park and the point beneath the satellite, and the delay is the range over c."""
    from presets_examples.constellations import build_starlink_gen1_constellation
    from wsim.engine_ref.orbits import link_geometry, satellite_state

    shell = build_starlink_gen1_constellation().shells[0]
    orbit = load_scenario(SCENARIO).nodes["sat-1"].orbit
    assert orbit is not None
    for sample in samples[::500]:
        geometry = link_geometry(
            satellite_state(shell, orbit.plane_index, orbit.satellite_index, sample["sim_time_s"]),
            30.0,
            120.0,
        )
        assert sample["elevation_deg"] == pytest.approx(geometry.elevation_deg, abs=1e-3)
        # The engine measures from the terminal, a metre and a half above the place.
        assert sample["slant_range_m"] == pytest.approx(geometry.slant_range_m, abs=2.0)
        assert sample["one_way_delay_s"] == pytest.approx(
            sample["slant_range_m"] / SPEED_OF_LIGHT_MPS, rel=1e-12
        )
        assert math.isfinite(sample["carrier_doppler_shift_hz"])
