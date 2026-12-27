"""The first validation experiment of the satellite line: ``leo_single_pass.yaml``.

One terminal at the assumed place of the park, and one pass of a satellite of the shell at 550 km,
run through the ``wsim`` command line the way its README tells a newcomer to. The run writes the
curves of elevation, slant range, one-way delay and ``Carrier Doppler Shift`` against time into its
event trace, and the gateway serves them as the curves of the run. The terminal sends traffic to a
gateway at the park through the satellite, and the run archives what became of it second by second
as its delivery curve: the curve of throughput against time over the pass (Q35).

The curves are checked where the figures of 3GPP and the geometry fix them (ADR-0015, "What
counts as checked"; Q35, Q49):

* the delay is least at the zenith, and within one percent of 2 ms for a satellite at 600 km —
  the orbit is run at that altitude too, beside the 550 km the experiment ships with;
* at the elevation of 10° the delay is what the slant range gives there, within one percent of the
  6.440 ms TR 38.811 Table 5.3.4.1-1 prints for 600 km;
* the ``Carrier Doppler Shift`` crosses zero at the closest approach, and takes its largest
  magnitude among the visible samples at the lowest elevation;
* the elevation is greatest at the closest approach.

The curve of the pass is checked against what the model says of it
(``docs/design/ntn-link-tier.md``, "What is assumed, and what is left"): the satellite's pattern
of beams in Ku band is some 35 km
across and moves with the satellite, so the park is served for a few seconds around the closest
approach and for no other second of the pass. The packets are delivered in those seconds and
nowhere else, the share lost is one everywhere else, and the rows add up to the run's own summary.
The CSV under ``scenarios_examples/results`` is the curve of the run, written by the same code, so
the document a person reads cannot drift from what the command makes.

A run made twice with one seed writes the same curves and the same table. Nothing here reads a
clock: the budget of running time and memory the experiment was given is measured by hand and
reported, not asserted.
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
from wsim.runtime import (
    DELIVERY_CURVE_CATEGORY,
    DeliverySecond,
    delivery_curve_csv,
    delivery_curve_uri,
    read_delivery_curve_parquet,
)
from wsim.runtime.trace import read_event_trace_parquet, trace_uri
from wsim.store import SqliteArtifactStore

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "scenarios_examples" / "leo_single_pass.yaml"
CURVE_DOCUMENT = ROOT / "scenarios_examples" / "results" / "leo_single_pass_delivery_curve.csv"
SPEED_OF_LIGHT_MPS = 299_792_458.0
ALTITUDE_M = 550_000.0
GEOMETRY_EVENT = "satellite_geometry"
TERMINAL = "node:ue"
GATEWAY = "node:gw"
#: The second in which the flows start and the one after the one in which they stop.
FIRST_SECOND_WITH_TRAFFIC = 1150
LAST_SECOND_WITH_TRAFFIC = 1649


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


def traced_by(store_root: Path, manifest: RunManifest, node_id: str) -> list[dict[str, Any]]:
    """The geometry samples of the run that ``node_id`` on the ground traced of its satellite, as
    the store holds them, in time order."""
    with SqliteArtifactStore(store_root) as store:
        digest = manifest.artifact_checksums["event_trace"]
        path = store.verify_file_sha256(trace_uri("event_trace", digest), digest)
        events = read_event_trace_parquet(path)
    traced = [
        event
        for event in events
        if event.event_kind == GEOMETRY_EVENT and event.target_id == node_id
    ]
    return [
        {"sim_time_s": event.sim_time_s, **event.payload}
        for event in sorted(traced, key=lambda event: event.sim_time_s)
    ]


def curves_of(store_root: Path, manifest: RunManifest) -> list[dict[str, Any]]:
    """The geometry samples of the terminal's service link, in time order."""
    return traced_by(store_root, manifest, TERMINAL)


def curve_of(store_root: Path, manifest: RunManifest) -> tuple[DeliverySecond, ...]:
    """The delivery curve the run archived, as the store holds it."""
    with SqliteArtifactStore(store_root) as store:
        digest = manifest.artifact_checksums[DELIVERY_CURVE_CATEGORY]
        path = store.verify_file_sha256(delivery_curve_uri(digest), digest)
        return read_delivery_curve_parquet(path)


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
    assert spec.environment.propagation.type == "prop.ntn_38_811.v1"
    assert {node.profile_id for node in spec.nodes.values()} == {"terminal", "gateway", "satellite"}
    orbit = spec.nodes["sat-1"].orbit
    assert orbit is not None and orbit.shell_id == "shell-550-53"
    assert {link.link_role.value for link in spec.logical_links.values()} == {"service", "feeder"}
    # Two flows, one each way, offered over the whole pass and nowhere else.
    assert {
        flow_id: (flow.src_node_id, flow.dst_node_id)
        for flow_id, flow in spec.traffic_flows.items()
    } == {
        "uplink": ("ue", "gw"),
        "downlink": ("gw", "ue"),
    }
    for flow in spec.traffic_flows.values():
        assert flow.start_s == 1150.0 and flow.stop_s == 1650.0
        assert flow.model.params["rate_pps"] == 10.0


def test_the_experiment_runs_from_the_command_line_and_names_its_constellation(runs: Any) -> None:
    first, again = runs["manifests"]

    assert first.runner_state.value == "succeeded"
    assert first.constellation_ref == "starlink-gen1@1.0.0"
    assert first.scenario_id == "leo-single-pass"
    # Twenty packets a second for 500 s: ten each way.
    assert first.metrics_summary.total_e2e_packets_sent == 10_000
    assert again.run_id == first.run_id
    assert again.artifact_checksums == first.artifact_checksums
    assert DELIVERY_CURVE_CATEGORY in first.artifact_checksums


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
    assert samples[-1]["sim_time_s"] == pytest.approx(1699.9, abs=0.2)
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
    # The pass the experiment follows crosses 7 km beside the zenith, at about 1398.8 s.
    assert max(elevation) == pytest.approx(89.57, abs=0.05)
    assert samples[closest]["sim_time_s"] == pytest.approx(1398.8, abs=0.1)


def test_the_delay_is_least_at_the_zenith_and_within_one_percent_of_the_altitude_over_c(
    samples: list[dict[str, Any]],
) -> None:
    """Over the park the pass reaches 89.6 degrees, not the zenith itself; the least delay is at
    that greatest elevation, and within one percent of what the altitude alone gives."""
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
        # The engine measures from the terminal, three metres above the place.
        assert sample["slant_range_m"] == pytest.approx(geometry.slant_range_m, abs=4.0)
        assert sample["one_way_delay_s"] == pytest.approx(
            sample["slant_range_m"] / SPEED_OF_LIGHT_MPS, rel=1e-12
        )
        assert math.isfinite(sample["carrier_doppler_shift_hz"])


# ---------------------------------------------------------------------------
# The curve of throughput against time over the pass
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def curve(runs: Any) -> tuple[DeliverySecond, ...]:
    return curve_of(runs["store_root"], runs["manifests"][0])


def test_the_gateway_is_not_traced_for_a_feeder_station_is_no_terminal(runs: Any) -> None:
    """The gateway stands at the park too, but is joined to the satellite by its ``Feeder Link``
    alone: a ``Feeder Station`` is not a terminal, and the engine observes none — its beams carry
    the ``Service Link`` s of terminals (ADR-0015, "The beams, the handover between satellites and
    the measures, as built"). The run traces what the terminal sees of the satellite and nothing of
    the gateway; the gateway's leg is in the delay of the packets that reach it instead."""
    spec = load_scenario(SCENARIO)
    assert {
        link.link_role.value
        for link in spec.logical_links.values()
        if "gw" in (link.src_node_id, link.dst_node_id)
    } == {"feeder"}
    gateway = traced_by(runs["store_root"], runs["manifests"][0], GATEWAY)
    terminal = curves_of(runs["store_root"], runs["manifests"][0])

    assert gateway == []
    assert {sample["satellite_node_id"] for sample in terminal} == {"sat-1"}


def test_the_curve_runs_over_every_second_of_the_run_and_the_traffic_over_the_pass(
    curve: Any,
) -> None:
    """A row to every second of the run; packets offered in every second from the rise of the
    satellite to its setting — from 1150 s to 1649 s, twenty a second, ten each way — and in no
    other second."""
    assert [row.second for row in curve] == list(range(1700))
    offered = [row.second for row in curve if row.packets_offered]
    assert (offered[0], offered[-1]) == (FIRST_SECOND_WITH_TRAFFIC, LAST_SECOND_WITH_TRAFFIC)
    assert offered == list(range(FIRST_SECOND_WITH_TRAFFIC, LAST_SECOND_WITH_TRAFFIC + 1))
    assert {row.packets_offered for row in curve if row.packets_offered} == {20}


def test_the_park_is_served_for_seconds_around_the_closest_approach_and_for_no_other_second(
    runs: Any, curve: Any
) -> None:
    """What the model says of the pass (``docs/design/ntn-link-tier.md``, "What is assumed, and
    what is left"): the satellite's pattern of beams in Ku band is some 35 km across and moves
    with the satellite at 7 km a second, so the park is served for a few seconds around the
    closest approach. The packets are delivered in the seconds around 1398.8 s and nowhere else;
    in every other second the share lost is one."""
    terminal = curves_of(runs["store_root"], runs["manifests"][0])
    closest = min(terminal, key=lambda sample: sample["slant_range_m"])["sim_time_s"]
    served = [row.second for row in curve if row.packets_delivered]

    assert 0 < len(served) <= 6
    assert min(served) <= closest <= max(served) + 1.0
    assert served == list(range(min(served), max(served) + 1))
    for row in curve:
        if row.packets_offered and row.second not in served:
            assert (row.packets_delivered, row.loss_share) == (0, 1.0)
            assert row.mean_delay_ms is None
    assert all(0.0 <= row.loss_share <= 1.0 for row in curve if row.packets_offered)


def test_the_rows_add_up_to_the_run_s_own_summary(runs: Any, curve: Any) -> None:
    """The packets the rows count as offered and as delivered are the run's own figures, and the
    bytes delivered are those of the delivered packets."""
    metrics = runs["manifests"][0].metrics_summary

    assert sum(row.packets_offered for row in curve) == metrics.total_e2e_packets_sent
    assert sum(row.packets_delivered for row in curve) == metrics.total_e2e_packets_delivered
    assert sum(row.packets_lost for row in curve) == (
        metrics.total_e2e_packets_sent - metrics.total_e2e_packets_delivered
    )
    assert sum(row.delivered_bytes for row in curve) == 128 * metrics.total_e2e_packets_delivered
    assert metrics.total_e2e_packets_delivered > 80


def test_the_delay_of_a_delivered_packet_is_the_path_over_the_satellite_and_the_wait_for_a_slot(
    samples: list[dict[str, Any]], curve: Any
) -> None:
    """The delay of the delivered packets is measured from their generation to their arrival: the
    two legs of the path over the satellite — twice the slant range at the closest approach over
    the speed of light — and the airtime of the packet and its wait for a slot besides, which are
    less than a frame of 10 ms. In the seconds served the throughput is what the delivered
    packets make."""
    delivered = [row for row in curve if row.packets_delivered]
    legs_ms = 1000.0 * 2.0 * min(sample["slant_range_m"] for sample in samples) / SPEED_OF_LIGHT_MPS

    assert legs_ms == pytest.approx(3.67, abs=0.01)
    for row in delivered:
        assert row.mean_delay_ms is not None
        assert legs_ms < row.mean_delay_ms < legs_ms + 10.0
        assert row.throughput_bps == pytest.approx(row.delivered_bytes * 8.0)
    full = [row for row in delivered if row.packets_delivered == row.packets_offered]
    assert full
    assert all(row.throughput_bps == pytest.approx(20 * 128 * 8.0) for row in full)


def test_the_csv_under_the_examples_is_the_curve_of_the_run(curve: Any) -> None:
    """The document a person reads is what the run archived, laid out by the same code: every
    second in which a packet was offered, and nothing else."""
    text = CURVE_DOCUMENT.read_text(encoding="utf-8")

    assert text == delivery_curve_csv(curve, every_second=False)
    lines = text.splitlines()
    assert len(lines) == 1 + LAST_SECOND_WITH_TRAFFIC - FIRST_SECOND_WITH_TRAFFIC + 1
