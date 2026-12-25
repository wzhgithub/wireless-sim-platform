"""Deterministic checkpoints of the reference engine: ``CheckpointableEngineAdapter`` (seam S2).

A run is cut in two at 5 s. The engine's state is saved to a checkpoint, loaded into another
engine, and the second half is run from there. Its outcome is compared with the same second half
of a run that was never interrupted, record for record, and an edit applied at the cut is shown to
change what follows and nothing before it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    interface_target,
    jammer_profile,
    knob_commit,
    node_target,
)

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    ControlScope,
    ResourceNotFoundError,
    SchemaValidationError,
    WsimError,
)
from wsim.contracts.protocols import CheckpointableEngineAdapter
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime.trace import TraceEvent

from .support import SHORT_PACKET_BYTES, access_profile, prepared

SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}
SEED = 11
#: The long run the main proof uses: ten seconds, cut at 5.0003 s, 0.3 ms into the packet ``a``
#: sends in its slot at 5.0 s, so that a transmission is on the air at the cut.
LONG_DURATION_S = 10.0
LONG_CUT_S = 5.0003
#: The same run shortened, for the tests that are not about the length.
SHORT_DURATION_S = 4.0
SHORT_CUT_S = 2.0003


def rich_scenario(duration_s: float = SHORT_DURATION_S) -> Any:
    """A run with every kind of state a checkpoint has to carry.

    A terminal that drives a closed route and sends Poisson traffic over TDMA, a pair that talks
    CSMA, a pulsed jammer, an outage in the middle of the run, fast fading, and Control Knob
    commits that take effect before the cut, at the cut and after it.
    """
    builder = ScenarioBuilder("resume", duration_s=duration_s)
    builder.with_propagation("prop.doppler_fast_fading.v1")
    builder.with_profiles(
        access_profile(
            "mover",
            mobility="mob.waypoints.v1",
            mobility_params={
                "waypoints_m": [[0.0, 0.0, 0.0], [60.0, 0.0, 0.0]],
                "speed_mps": 12.0,
                "closed_loop": True,
            },
        ),
        access_profile("listener"),
        access_profile(
            "contender", stack="mac.csma.v1", stack_params={"contention_window_slots": 7}
        ),
        access_profile("prb-sender", stack="mac.prb_ofdma.v1", stack_params={"total_prbs": 20}),
        jammer_profile(),
    )
    builder.with_node("a", "mover", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "listener", position=(80.0, 0.0, 1.5))
    builder.with_node("c", "contender", position=(40.0, 60.0, 1.5))
    builder.with_node("d", "contender", position=(100.0, 60.0, 1.5))
    builder.with_node("p", "prb-sender", position=(20.0, 120.0, 1.5))
    builder.with_node("q", "listener", position=(80.0, 120.0, 1.5))
    builder.with_node("j", "jammer", position=(60.0, 30.0, 10.0))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_link("c", "rf0", "d", "rf0")
    builder.with_link("p", "rf0", "q", "rf0")
    builder.with_flow(
        "poisson",
        "a",
        "b",
        traffic="traffic.poisson.v1",
        rate_pps=30.0,
        packet_size_bytes=SHORT_PACKET_BYTES,
        mcs=0,
    )
    builder.with_flow("bursty", "c", "d", rate_pps=80.0, packet_size_bytes=32, mcs=1)
    builder.with_flow("grants", "p", "q", rate_pps=300.0, packet_size_bytes=16, mcs=1)
    builder.with_jammer(
        "pulsed",
        "j",
        waveform="jammer.pulsed.v1",
        pulse_period_s=0.05,
        duty_cycle=0.3,
        start_s=2.0,
        stop_s=8.0,
    )
    builder.with_fault(
        "d-out", ControlScope(node_ids=("d",)), "fault.node_outage.v1", start_s=3.0, end_s=7.0
    )
    return builder.build()


def commits_at_start(
    adapter: ReferenceDiscreteEventAdapter, duration_s: float = SHORT_DURATION_S
) -> None:
    """Control Knob commits handed to the engine before the run starts.

    Some take effect before the cut, one falls due a hair after it (so it is waiting for its
    boundary at the cut), and the rest after it.
    """
    cut_s = cut_of(duration_s)
    for commit in (
        knob_commit(interface_target("a"), "radio.tx_power_dbm", 24.0, apply_at_s=0.5),
        knob_commit(interface_target("c"), "radio.mcs", 2, apply_at_s=1.0),
        knob_commit(interface_target("b"), "radio.center_freq_hz", 2.401e9, apply_at_s=cut_s - 0.7),
        knob_commit(interface_target("a"), "radio.mcs", 1, apply_at_s=cut_s + 0.0001),
        knob_commit(interface_target("c"), "radio.tx_power_dbm", 18.0, apply_at_s=cut_s + 0.5),
        knob_commit(
            interface_target("p"), "mac.prb_scheduler", "priority", apply_at_s=cut_s + 0.54
        ),
        knob_commit(
            node_target("q"),
            "routing.next_hop",
            {"dst_node_id": "*", "next_hop_node_id": "b"},
            apply_at_s=cut_s + 1.0,
        ),
        knob_commit(node_target("b"), "node.enabled", False, apply_at_s=cut_s + 1.5),
        knob_commit(node_target("b"), "node.enabled", True, apply_at_s=cut_s + 1.8),
    ):
        adapter.apply_knob_commit(commit)


def cut_of(duration_s: float) -> float:
    return LONG_CUT_S if duration_s == LONG_DURATION_S else SHORT_CUT_S


_PLANS: dict[float, BuildPlan] = {}
_WHOLE: dict[float, ReferenceDiscreteEventAdapter] = {}


def rich_plan(duration_s: float = SHORT_DURATION_S) -> Any:
    """The compiled ``BuildPlan`` of the rich scenario, compiled once per duration."""
    if duration_s not in _PLANS:
        _PLANS[duration_s] = compile_scenario(
            rich_scenario(duration_s), reference_capability_manifest()
        )
    return _PLANS[duration_s]


def staged(
    path: Path, sha256: str, duration_s: float = SHORT_DURATION_S
) -> ReferenceDiscreteEventAdapter:
    """An engine that was never prepared and has the checkpoint staged on it."""
    engine = ReferenceDiscreteEventAdapter()
    engine.load_checkpoint(path, sha256)
    engine.prepare(rich_plan(duration_s), {}, SEED)
    return engine


def uninterrupted(
    *, until_s: float | None = None, duration_s: float = SHORT_DURATION_S
) -> ReferenceDiscreteEventAdapter:
    """A run of the rich scenario from the start to ``until_s`` (the whole run by default).

    A whole run is computed once and kept: nothing in it changes between tests.
    """
    if until_s is None:
        if duration_s not in _WHOLE:
            _WHOLE[duration_s] = uninterrupted(until_s=duration_s, duration_s=duration_s)
        return _WHOLE[duration_s]
    adapter = prepared(rich_scenario(duration_s), seed=SEED)
    commits_at_start(adapter, duration_s)
    adapter.step_until(until_s)
    return adapter


def cut_and_resume(
    tmp_path: Path,
    *,
    duration_s: float = SHORT_DURATION_S,
    cut_s: float | None = None,
    edit: Callable[[ReferenceDiscreteEventAdapter], None] | None = None,
) -> tuple[ReferenceDiscreteEventAdapter, float, str, int]:
    """Save a checkpoint at ``cut_s`` and stage it on an engine that was never prepared, then run
    on to the end of the scenario."""
    moment = cut_of(duration_s) if cut_s is None else cut_s
    path = tmp_path / "cut.json"
    time_s, sha256 = uninterrupted(until_s=moment, duration_s=duration_s).save_checkpoint(path)
    second = staged(path, sha256, duration_s)
    carried = len(second.collect_trace_events())
    if edit is not None:
        edit(second)
    second.step_until(duration_s)
    return second, time_s, sha256, carried


def test_the_engine_implements_the_checkpoint_seam() -> None:
    adapter = ReferenceDiscreteEventAdapter()

    assert callable(adapter.save_checkpoint) and callable(adapter.load_checkpoint)
    assert set(CheckpointableEngineAdapter.__protocol_attrs__) >= {  # type: ignore[attr-defined]
        "save_checkpoint",
        "load_checkpoint",
        "prepare",
        "step_until",
        "collect_results",
    }


def test_a_checkpoint_is_canonical_json_stamped_with_its_time_and_the_plan_it_belongs_to(
    tmp_path: Path,
) -> None:
    adapter = uninterrupted(until_s=4.0)
    path = tmp_path / "state.json"

    time_s, sha256 = adapter.save_checkpoint(path)

    raw = path.read_bytes()
    assert time_s == pytest.approx(4.0)
    assert sha256 == hashlib.sha256(raw).hexdigest()
    document = json.loads(raw, parse_constant=_refuse_non_finite)
    assert document["sim_time_s"] == pytest.approx(4.0)
    assert document["build_plan_digest"] == reference_plan_digest()
    assert document["base_seed"] == SEED
    assert document["packet_record_count"] == len(adapter.collect_results().packet_records)
    assert document["engine_event_count"] == len(adapter.collect_trace_events())
    assert set(document) >= {"checkpoint_format", "checkpoint_version", "engine", "state"}


def _refuse_non_finite(token: str) -> None:
    raise AssertionError(f"the checkpoint is not strict JSON: it writes {token}")


def reference_plan_digest() -> str:
    return str(rich_plan().build_plan_digest)


def test_the_same_state_always_gives_the_same_checkpoint_bytes(tmp_path: Path) -> None:
    digests: set[str] = set()
    for _ in range(2):
        path = tmp_path / f"{len(digests)}.json"
        digests.add(uninterrupted(until_s=4.0).save_checkpoint(path)[1])

    assert len(digests) == 1


def test_an_engine_that_was_never_prepared_cannot_save_a_checkpoint(tmp_path: Path) -> None:
    with pytest.raises(WsimError, match="not prepared"):
        ReferenceDiscreteEventAdapter().save_checkpoint(tmp_path / "none.json")


def test_the_second_half_resumed_from_a_checkpoint_is_the_second_half_of_an_uninterrupted_run(
    tmp_path: Path,
) -> None:
    whole = uninterrupted(duration_s=LONG_DURATION_S)
    resumed, time_s, _, carried = cut_and_resume(tmp_path, duration_s=LONG_DURATION_S)

    assert time_s == pytest.approx(LONG_CUT_S)
    assert resumed.collect_results() == whole.collect_results()
    assert resumed.collect_trace_events() == whole.collect_trace_events()
    assert resumed.coupling_edges() == whole.coupling_edges()
    assert resumed.prb_allocations() == whole.prb_allocations()
    assert resumed.handovers() == whole.handovers()
    # Nothing before the cut was computed again: every event the resumed engine emitted itself
    # is at or after the cut, and there are exactly as many as the uninterrupted run has there.
    emitted = resumed.collect_trace_events()[carried:]
    assert emitted and all(event.sim_time_s >= LONG_CUT_S for event in emitted)
    before_the_cut = sum(
        1 for event in whole.collect_trace_events() if event.sim_time_s < LONG_CUT_S
    )
    assert len(emitted) == len(whole.collect_trace_events()) - carried
    assert carried == before_the_cut


def test_a_view_read_right_after_the_resume_is_the_view_of_the_uninterrupted_engine_at_the_cut(
    tmp_path: Path,
) -> None:
    whole = uninterrupted(until_s=SHORT_CUT_S)
    path = tmp_path / "cut.json"
    time_s, sha256 = whole.save_checkpoint(path)
    resumed = staged(path, sha256)

    targets = sorted(f"node:{name}" for name in ("a", "b", "c", "d", "p", "q", "j")) + [
        "iface:a:rf0",
        "iface:c:rf0",
        "iface:p:rf0",
        "global",
    ]

    assert resumed.current_time_s == pytest.approx(time_s)
    assert resumed.snapshot_views(targets) == whole.snapshot_views(targets)


def test_a_checkpoint_can_be_loaded_into_an_engine_that_is_already_running_another_run(
    tmp_path: Path,
) -> None:
    whole = uninterrupted()
    path = tmp_path / "cut.json"
    time_s, sha256 = uninterrupted(until_s=SHORT_CUT_S).save_checkpoint(path)
    other = uninterrupted(until_s=1.5)  # a run of its own, behind the checkpoint

    loaded_at = other.load_checkpoint(path, sha256)

    assert loaded_at == pytest.approx(time_s)
    assert other.current_time_s == pytest.approx(SHORT_CUT_S)
    other.step_until(SHORT_DURATION_S)
    assert other.collect_results() == whole.collect_results()
    assert other.collect_trace_events() == whole.collect_trace_events()


def test_a_run_can_be_resumed_from_a_checkpoint_of_a_resumed_run(tmp_path: Path) -> None:
    whole = uninterrupted()
    path = tmp_path / "first.json"
    _, sha256 = uninterrupted(until_s=2.0).save_checkpoint(path)
    resumed_once = staged(path, sha256)
    resumed_once.step_until(3.0)
    path = tmp_path / "second.json"
    _, sha256 = resumed_once.save_checkpoint(path)
    resumed_twice = staged(path, sha256)

    resumed_twice.step_until(SHORT_DURATION_S)

    assert resumed_twice.collect_results() == whole.collect_results()
    assert resumed_twice.collect_trace_events() == whole.collect_trace_events()


def test_a_checkpoint_taken_before_the_first_step_resumes_the_whole_run(tmp_path: Path) -> None:
    whole = uninterrupted()
    fresh = prepared(rich_scenario(), seed=SEED)
    commits_at_start(fresh)
    path = tmp_path / "start.json"
    time_s, sha256 = fresh.save_checkpoint(path)
    resumed = staged(path, sha256)

    resumed.step_until(SHORT_DURATION_S)

    assert time_s == 0.0
    assert resumed.collect_results() == whole.collect_results()
    assert resumed.collect_trace_events() == whole.collect_trace_events()


def test_a_corrupted_checkpoint_is_refused_as_invalid(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.json"
    _, _ = uninterrupted(until_s=4.0).save_checkpoint(path)

    for corrupt in (b"{not json", b"[]", b"{}", b'{"sim_time_s": 4.0}'):
        path.write_bytes(corrupt)
        with pytest.raises(SchemaValidationError) as refused:
            ReferenceDiscreteEventAdapter().load_checkpoint(
                path, hashlib.sha256(corrupt).hexdigest()
            )
        assert refused.value.http_status == 400


def test_a_tampered_checkpoint_whose_digest_no_longer_matches_is_refused_as_damaged(
    tmp_path: Path,
) -> None:
    path = tmp_path / "tampered.json"
    _, sha256 = uninterrupted(until_s=4.0).save_checkpoint(path)
    document = json.loads(path.read_bytes())
    document["sim_time_s"] = 9.0
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ArtifactIntegrityError) as refused:
        ReferenceDiscreteEventAdapter().load_checkpoint(path, sha256)

    assert refused.value.http_status == 409


def test_a_checkpoint_that_is_not_there_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(ResourceNotFoundError):
        ReferenceDiscreteEventAdapter().load_checkpoint(tmp_path / "missing.json", "0" * 64)


def test_a_checkpoint_of_another_build_plan_is_refused(tmp_path: Path) -> None:
    from test_engine_and_golden_phy.support import single_link_scenario

    path = tmp_path / "plan.json"
    _, sha256 = uninterrupted(until_s=4.0).save_checkpoint(path)
    other = single_link_scenario()
    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)

    with pytest.raises(ArtifactIntegrityError, match="BuildPlan"):
        resumed.prepare(compile_scenario(other, reference_capability_manifest()), {}, 11)


def test_an_edit_applied_at_the_cut_changes_what_follows_and_nothing_before_it(
    tmp_path: Path,
) -> None:
    whole = uninterrupted()
    before = [
        record
        for record in whole.collect_results().packet_records
        if record.sim_time_s < SHORT_CUT_S
    ]

    def switch_off(resumed: ReferenceDiscreteEventAdapter) -> None:
        resumed.apply_knob_commit(
            knob_commit(node_target("d"), "node.enabled", False, apply_at_s=SHORT_CUT_S)
        )

    edited, _, _, carried = cut_and_resume(tmp_path, edit=switch_off)

    records = edited.collect_results().packet_records
    assert [record for record in records if record.sim_time_s < SHORT_CUT_S] == before
    assert [record for record in records if record.sim_time_s >= SHORT_CUT_S] != [
        record
        for record in whole.collect_results().packet_records
        if record.sim_time_s >= SHORT_CUT_S
    ]
    # The edit is one commit, handed to the resumed engine: everything else it did after the cut
    # was computed from the checkpoint on, and nothing before the cut was computed again.
    emitted = edited.collect_trace_events()[carried:]
    assert all(event.sim_time_s >= SHORT_CUT_S for event in emitted)
    assert [event.event_kind for event in emitted][:1] == ["knob_commit_scheduled"]
    assert any(
        record.failure_reason is not None and record.failure_reason.value == "NODE_FAILED"
        for record in records
        if record.sim_time_s >= SHORT_CUT_S
    )


def test_a_knob_commit_falls_due_at_the_cut_in_both_runs_alike(tmp_path: Path) -> None:
    whole = uninterrupted()
    resumed, *_ = cut_and_resume(tmp_path)

    def due(adapter: ReferenceDiscreteEventAdapter) -> list[tuple[float, Any, Any]]:
        return [
            (event.sim_time_s, event.target_id, event.payload["value"])
            for event in adapter.collect_trace_events()
            if event.event_kind == "knob_commit_applied"
        ]

    assert due(resumed) == due(whole)
    assert any(abs(at - SHORT_CUT_S) < 0.05 for at, _, _ in due(whole))


def test_events_are_traced_in_virtual_time_order_after_a_resume(tmp_path: Path) -> None:
    resumed, *_ = cut_and_resume(tmp_path)
    times = [event.sim_time_s for event in resumed.collect_trace_events()]

    assert times == sorted(times)
    assert all(isinstance(event, TraceEvent) for event in resumed.collect_trace_events())
