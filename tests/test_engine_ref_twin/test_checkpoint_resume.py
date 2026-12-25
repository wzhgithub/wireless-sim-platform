"""Deterministic checkpoints of the reference engine: ``CheckpointableEngineAdapter`` (seam S2).

A run is cut in two at one instant. The engine's state is saved to a checkpoint, loaded into
another engine, and the second half is run from there. What that engine reports from the cut on is
compared with the same stretch of a run that was never interrupted, record for record and event
for event; its metrics are compared with the whole uninterrupted run. A checkpoint is shown to
stay small whatever the run produced before it, to refuse a file that was tampered with however
its digest was made to match, and to hand a run resumed from it exactly as it was — even when a
transmission had just been cut short at the cut.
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
    single_link_scenario,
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
#: Airtime of the packet ``a`` has on the air at the short cut (64 bytes at MCS 0).
AIRTIME_OF_A = (24 + SHORT_PACKET_BYTES) * 8 / 1e6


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
) -> tuple[ReferenceDiscreteEventAdapter, float, str, Path]:
    """Save a checkpoint at ``cut_s`` and stage it on an engine that was never prepared, then run
    on to the end of the scenario."""
    moment = cut_of(duration_s) if cut_s is None else cut_s
    path = tmp_path / "cut.json"
    time_s, sha256 = uninterrupted(until_s=moment, duration_s=duration_s).save_checkpoint(path)
    second = staged(path, sha256, duration_s)
    if edit is not None:
        edit(second)
    second.step_until(duration_s)
    return second, time_s, sha256, path


def traced_at_cut(moment_s: float, duration_s: float = SHORT_DURATION_S) -> tuple[int, int]:
    """How many packet records and engine events a run has traced when it stands at
    ``moment_s``; what it traces afterwards starts there."""
    stopped = uninterrupted(until_s=moment_s, duration_s=duration_s)
    return (
        len(stopped.collect_results().packet_records),
        len(stopped.collect_trace_events()),
    )


def assert_resumed_alike(
    whole: ReferenceDiscreteEventAdapter,
    resumed: ReferenceDiscreteEventAdapter,
    moment_s: float,
    *,
    duration_s: float = SHORT_DURATION_S,
    saved: ReferenceDiscreteEventAdapter | None = None,
) -> None:
    """``resumed``, taken from a checkpoint at ``moment_s``, reports exactly what the
    uninterrupted ``whole`` reported after it had traced as far as the checkpoint.

    How far that is is read off a run stopped at ``moment_s``, or off ``saved``, the engine that
    wrote the checkpoint, when more happened at that instant before it was written. And the
    metrics of ``resumed`` describe the whole run.
    """
    if saved is None:
        records_before, events_before = traced_at_cut(moment_s, duration_s)
    else:
        records_before = len(saved.collect_results().packet_records)
        events_before = len(saved.collect_trace_events())
    records = resumed.collect_results().packet_records
    assert records
    assert all(record.sim_time_s >= moment_s - 1e-9 for record in records)
    assert list(records) == list(whole.collect_results().packet_records)[records_before:]
    events = resumed.collect_trace_events()
    assert all(event.sim_time_s >= moment_s - 1e-9 for event in events)
    assert list(events) == list(whole.collect_trace_events())[events_before:]
    assert_resumed_metrics(
        whole.collect_results().metrics_summary, resumed.collect_results().metrics_summary
    )


def assert_resumed_metrics(whole: Any, resumed: Any) -> None:
    """Every count is the whole run's; each mean is the whole run's to within the rounding of
    adding two sums instead of taking one."""
    for name, value in whole.model_dump().items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if name.startswith("mean_"):
            assert getattr(resumed, name) == pytest.approx(value, rel=1e-12, abs=1e-12), name
        else:
            assert getattr(resumed, name) == value, name


def read_document(path: Path) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(path.read_bytes())
    return document


def rewrite(path: Path, document: dict[str, Any], mutate: Callable[[dict[str, Any]], None]) -> str:
    """Write ``document`` with ``mutate`` applied to its state; return the digest that matches
    what was written, as a tamperer who recomputes it would have."""
    mutate(document["state"])
    data = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def hostile(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], *, text: str | None = None
) -> SchemaValidationError:
    """A checkpoint of the rich run whose state was changed by ``mutate`` (or whose text has
    ``text`` in place of the state's time), handed to an engine with the digest that matches."""
    path = tmp_path / "hostile.json"
    _, digest = uninterrupted(until_s=SHORT_CUT_S).save_checkpoint(path)
    if text is not None:
        data = path.read_bytes()
        old = f'"now":{SHORT_CUT_S!r}'.encode()
        assert old in data, data[:400]
        data = data.replace(old, text.encode(), 1)
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
    else:
        digest = rewrite(path, read_document(path), mutate)
    # The checkpoint is staged on an engine that was never prepared, and the engine is then
    # prepared: the refusal comes by then, as a 400, and leaves the engine without a run.
    engine = ReferenceDiscreteEventAdapter()
    with pytest.raises(SchemaValidationError) as refused:
        engine.load_checkpoint(path, digest)
        engine.prepare(rich_plan(), {}, SEED)
    assert refused.value.http_status == 400
    assert repr(engine) == "ReferenceDiscreteEventAdapter(unprepared)"
    return refused.value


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
    adapter = uninterrupted(until_s=1.0)
    path = tmp_path / "state.json"

    time_s, sha256 = adapter.save_checkpoint(path)

    raw = path.read_bytes()
    assert time_s == pytest.approx(1.0)
    assert sha256 == hashlib.sha256(raw).hexdigest()
    document = json.loads(raw, parse_constant=_refuse_non_finite)
    assert document["sim_time_s"] == pytest.approx(1.0)
    assert document["build_plan_digest"] == reference_plan_digest()
    assert document["base_seed"] == SEED
    assert document["packet_record_count"] == len(adapter.collect_results().packet_records)
    assert document["engine_event_count"] == len(adapter.collect_trace_events())
    assert set(document) >= {"checkpoint_format", "checkpoint_version", "engine", "state"}
    assert b"NaN" not in raw and b"Infinity" not in raw


def _refuse_non_finite(token: str) -> None:
    raise AssertionError(f"the checkpoint is not strict JSON: it writes {token}")


def reference_plan_digest() -> str:
    return str(rich_plan().build_plan_digest)


def test_the_same_state_always_gives_the_same_checkpoint_bytes(tmp_path: Path) -> None:
    digests: set[str] = set()
    for _ in range(2):
        path = tmp_path / f"{len(digests)}.json"
        digests.add(uninterrupted(until_s=1.0).save_checkpoint(path)[1])

    assert len(digests) == 1


def test_an_engine_that_was_never_prepared_cannot_save_a_checkpoint(tmp_path: Path) -> None:
    with pytest.raises(WsimError, match="not prepared"):
        ReferenceDiscreteEventAdapter().save_checkpoint(tmp_path / "none.json")


def test_a_checkpoint_stays_small_however_much_the_run_produced_before_it(tmp_path: Path) -> None:
    """A checkpoint holds what the run needs to go on. What the run produced — packet records,
    engine events, allocations — is kept as counts, so the file does not grow with them."""
    early = tmp_path / "early.json"
    late = tmp_path / "late.json"
    uninterrupted(until_s=0.5).save_checkpoint(early)
    uninterrupted(until_s=SHORT_DURATION_S - 0.1).save_checkpoint(late)

    early_size, late_size = early.stat().st_size, late.stat().st_size
    assert early_size < 64 * 1024 and late_size < 64 * 1024
    assert late_size < 4 * early_size
    state = read_document(late)["state"]
    assert not {"packet_records", "engine_events", "prb_allocations", "handovers"} & set(state)
    produced = len(uninterrupted().collect_results().packet_records)
    assert produced > 1000  # a run that produced all this is held in a few kilobytes
    assert read_document(late)["packet_record_count"] > produced // 2


def test_the_second_half_resumed_from_a_checkpoint_is_the_second_half_of_an_uninterrupted_run(
    tmp_path: Path,
) -> None:
    whole = uninterrupted(duration_s=LONG_DURATION_S)
    resumed, time_s, _, _ = cut_and_resume(tmp_path, duration_s=LONG_DURATION_S)

    assert time_s == pytest.approx(LONG_CUT_S)
    assert resumed.current_time_s == pytest.approx(LONG_DURATION_S)
    assert_resumed_alike(whole, resumed, LONG_CUT_S, duration_s=LONG_DURATION_S)
    # What the run made before the cut is not carried: the records are the second half's.
    assert len(resumed.collect_results().packet_records) < len(
        whole.collect_results().packet_records
    )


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
    assert_resumed_alike(whole, other, SHORT_CUT_S)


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

    # The second checkpoint counted the first stretch; the counts are not taken twice.
    assert_resumed_alike(whole, resumed_twice, 3.0)
    assert resumed_twice.collect_results().metrics_summary.total_hop_transmissions == (
        whole.collect_results().metrics_summary.total_hop_transmissions
    )


def test_a_checkpoint_taken_before_the_first_step_resumes_the_whole_run(tmp_path: Path) -> None:
    whole = uninterrupted()
    fresh = prepared(rich_scenario(), seed=SEED)
    commits_at_start(fresh)
    path = tmp_path / "start.json"
    time_s, sha256 = fresh.save_checkpoint(path)
    resumed = staged(path, sha256)

    resumed.step_until(SHORT_DURATION_S)

    assert time_s == 0.0
    assert_resumed_alike(whole, resumed, 0.0, saved=fresh)


def test_a_corrupted_checkpoint_is_refused_as_invalid(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.json"
    uninterrupted(until_s=1.0).save_checkpoint(path)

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
    _, sha256 = uninterrupted(until_s=1.0).save_checkpoint(path)
    document = read_document(path)
    document["sim_time_s"] = 9.0
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ArtifactIntegrityError) as refused:
        ReferenceDiscreteEventAdapter().load_checkpoint(path, sha256)

    assert refused.value.http_status == 409


def test_a_checkpoint_that_is_not_there_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(ResourceNotFoundError):
        ReferenceDiscreteEventAdapter().load_checkpoint(tmp_path / "missing.json", "0" * 64)


def test_a_checkpoint_of_another_build_plan_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    _, sha256 = uninterrupted(until_s=1.0).save_checkpoint(path)
    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)

    with pytest.raises(ArtifactIntegrityError, match="BuildPlan"):
        resumed.prepare(
            compile_scenario(single_link_scenario(), reference_capability_manifest()), {}, SEED
        )


def test_a_staged_checkpoint_survives_a_prepare_for_another_plan(tmp_path: Path) -> None:
    """Preparing the wrong plan refuses the checkpoint and leaves it staged, so that preparing
    the right plan next still resumes the run from it."""
    path = tmp_path / "plan.json"
    _, sha256 = uninterrupted(until_s=SHORT_CUT_S).save_checkpoint(path)
    engine = ReferenceDiscreteEventAdapter()
    engine.load_checkpoint(path, sha256)
    other = compile_scenario(single_link_scenario(), reference_capability_manifest())
    with pytest.raises(ArtifactIntegrityError):
        engine.prepare(other, {}, SEED)

    engine.prepare(rich_plan(), {}, SEED)

    assert engine.current_time_s == pytest.approx(SHORT_CUT_S)
    engine.step_until(SHORT_DURATION_S)
    assert_resumed_alike(uninterrupted(), engine, SHORT_CUT_S)


def test_a_checkpoint_taken_right_after_a_transmission_was_cut_resumes_exactly(
    tmp_path: Path,
) -> None:
    """A node switched off in the middle of a transmission finishes it at once, while its own end
    event is still waiting. A checkpoint taken in between carries both, and a run resumed from it
    goes as the uninterrupted one goes."""
    moment = SHORT_CUT_S
    before_its_end = moment + 0.0002  # the cut packet would have ended at moment + 0.0004

    def cut_sender(adapter: ReferenceDiscreteEventAdapter) -> None:
        adapter.apply_knob_commit(
            knob_commit(node_target("a"), "node.enabled", False, apply_at_s=moment)
        )

    saved = uninterrupted(until_s=moment)
    cut_sender(saved)
    saved.step_until(before_its_end)
    path = tmp_path / "cut.json"
    _, sha256 = saved.save_checkpoint(path)
    # The cut wrote its packet's record at once, dated at the end of the airtime that packet
    # would have had: a moment the run has not reached when the checkpoint is taken.
    (cut_record,) = [
        record
        for record in saved.collect_results().packet_records
        if record.src_node_id == "a"
        and not record.delivered_hop
        and record.sim_time_s >= moment
        and record.sim_time_s <= moment + AIRTIME_OF_A
    ]
    assert saved.current_time_s < cut_record.sim_time_s < moment + AIRTIME_OF_A

    reference = uninterrupted(until_s=moment)
    cut_sender(reference)
    reference.step_until(SHORT_DURATION_S)

    staged_engine = staged(path, sha256)
    staged_engine.step_until(SHORT_DURATION_S)
    assert_resumed_alike(reference, staged_engine, moment, saved=saved)

    running = uninterrupted(until_s=1.0)
    assert running.load_checkpoint(path, sha256) == pytest.approx(before_its_end)
    running.step_until(SHORT_DURATION_S)
    assert_resumed_alike(reference, running, moment, saved=saved)


def test_an_edit_applied_at_the_cut_changes_what_follows_and_nothing_before_it(
    tmp_path: Path,
) -> None:
    def switch_off(resumed: ReferenceDiscreteEventAdapter) -> None:
        resumed.apply_knob_commit(
            knob_commit(node_target("d"), "node.enabled", False, apply_at_s=SHORT_CUT_S)
        )

    edited, _, _, _ = cut_and_resume(tmp_path, edit=switch_off)
    plain, _, _, _ = cut_and_resume(tmp_path)

    after_edit = edited.collect_results().packet_records
    after_plain = plain.collect_results().packet_records
    assert after_edit and after_edit != after_plain
    # The edit is one commit, handed to the resumed engine at the cut, and the first thing the
    # engine traced after the cut is its scheduling.
    first = edited.collect_trace_events()[0]
    assert first.sim_time_s == pytest.approx(SHORT_CUT_S)
    assert first.event_kind == "knob_commit_scheduled"
    assert any(
        record.failure_reason is not None and record.failure_reason.value == "NODE_FAILED"
        for record in after_edit
    )


def test_a_knob_commit_falls_due_at_the_cut_in_both_runs_alike(tmp_path: Path) -> None:
    whole = uninterrupted()
    resumed, _, _, _ = cut_and_resume(tmp_path)

    def due(adapter: ReferenceDiscreteEventAdapter) -> list[tuple[float, str, Any]]:
        return [
            (event.sim_time_s, event.target_id, event.payload["value"])
            for event in adapter.collect_trace_events()
            if event.event_kind == "knob_commit_applied"
        ]

    # The commit that fell due a hair after the cut, and so was waiting at the checkpoint, is
    # applied by the resumed run as the uninterrupted run applied it.
    before = due(uninterrupted(until_s=SHORT_CUT_S))
    assert due(resumed) == due(whole)[len(before) :]
    assert abs(due(resumed)[0][0] - SHORT_CUT_S) < 0.05


def test_events_are_traced_in_virtual_time_order_after_a_resume(tmp_path: Path) -> None:
    resumed, _, _, _ = cut_and_resume(tmp_path)
    times = [event.sim_time_s for event in resumed.collect_trace_events()]

    assert times == sorted(times)
    assert all(isinstance(event, TraceEvent) for event in resumed.collect_trace_events())


# -- a checkpoint written to harm the run


def test_nothing_in_a_checkpoint_names_code_to_import_or_run(tmp_path: Path) -> None:
    marker = tmp_path / "written-by-the-checkpoint"

    def plant(state: dict[str, Any]) -> None:
        state["now"] = {"$enum": ["os.system", f"touch {marker}"]}

    hostile(tmp_path, plant)

    def plant_deeper(state: dict[str, Any]) -> None:
        state["interfaces"][0][1]["tx_power_dbm"] = {"$enum": ["os.system", f"touch {marker}"]}

    hostile(tmp_path, plant_deeper)
    assert not marker.exists()


@pytest.mark.parametrize(
    "mark",
    [
        {"$import": ["os", "system", "true"]},
        {"$call": ["subprocess.run", ["true"]]},
        {"$type": "os.system"},
        {"$object": ["anything", "anywhere"]},
        {"$bytes": "AAAA"},
    ],
    ids=["import", "call", "type", "object", "bytes"],
)
def test_a_mark_the_format_does_not_define_is_refused(tmp_path: Path, mark: Any) -> None:
    hostile(tmp_path, lambda state: state.__setitem__("now", mark))


@pytest.mark.parametrize("dtype", ["object", "O", "str", "datetime64", "<U8", "V16", "complex256"])
def test_an_array_of_a_type_that_is_not_a_plain_numeric_one_is_refused(
    tmp_path: Path, dtype: str
) -> None:
    hostile(
        tmp_path,
        lambda state: state["interfaces"][0][1].__setitem__(
            "busy_wait_s", {"$array": [dtype, [1], [0]]}
        ),
    )


def test_a_state_nested_too_deeply_is_refused_without_exhausting_the_stack(tmp_path: Path) -> None:
    nested: Any = 0
    for _ in range(500):
        nested = [nested]

    def bury(state: dict[str, Any]) -> None:
        state["edges_evaluated"] = nested

    assert hostile(tmp_path, bury).http_status == 400

    deep = "[" * 200_000 + "]" * 200_000
    assert hostile(tmp_path, lambda state: None, text=deep).http_status == 400


@pytest.mark.parametrize("written", ['{"$number": "nan"}', "NaN", "1e999", "-1e999"])
def test_a_virtual_time_that_is_nan_or_infinite_is_refused(tmp_path: Path, written: str) -> None:
    hostile(tmp_path, lambda state: None, text=written)


def test_the_state_has_to_stand_at_the_time_the_checkpoint_names(tmp_path: Path) -> None:
    def move(state: dict[str, Any]) -> None:
        state["now"] = 99.0

    hostile(tmp_path, move)


@pytest.mark.parametrize(
    "written", ['{"$number": "nan"}', '{"$number": "inf"}', '{"$number": "-inf"}']
)
def test_a_number_that_is_nan_or_infinite_is_refused_where_it_means_something(
    tmp_path: Path, written: str
) -> None:
    def plant(state: dict[str, Any]) -> None:
        state["interfaces"][0][1]["tx_power_dbm"] = json.loads(written)

    hostile(tmp_path, plant)


def test_an_infinite_number_is_accepted_only_in_a_field_where_the_engine_computes_one(
    tmp_path: Path,
) -> None:
    """A signal that is absent has a level of minus infinity dBm; a transmit power never has."""
    path = tmp_path / "sound.json"
    _, digest = uninterrupted(until_s=SHORT_CUT_S).save_checkpoint(path)

    def absent(state: dict[str, Any]) -> None:
        state["interfaces"][0][1]["last_sinr_db"] = {"$number": "-inf"}

    digest = rewrite(path, read_document(path), absent)
    engine = ReferenceDiscreteEventAdapter()
    engine.load_checkpoint(path, digest)  # stands: no refusal

    assert engine.load_checkpoint(path, digest) == pytest.approx(SHORT_CUT_S)


def test_a_state_that_leaves_out_a_radio_interface_of_the_plan_is_refused(tmp_path: Path) -> None:
    def drop(state: dict[str, Any]) -> None:
        state["interfaces"].pop(3)

    hostile(tmp_path, drop)


def test_a_state_that_names_what_the_plan_does_not_hold_is_refused(tmp_path: Path) -> None:
    def add_interface(state: dict[str, Any]) -> None:
        state["interfaces"].append(["iface:nobody:rf0", dict(state["interfaces"][0][1])])

    def add_node(state: dict[str, Any]) -> None:
        state["nodes"].append(["nobody", dict(state["nodes"][0][1])])

    def add_flow(state: dict[str, Any]) -> None:
        state["flows"].append(["no-flow", {"emitted": 0, "rng": {}}])

    def unknown_link(state: dict[str, Any]) -> None:
        state["links_in_outage"].append("no-such-link")

    for mutate in (add_interface, add_node, add_flow, unknown_link):
        hostile(tmp_path, mutate)


def test_a_reference_to_something_the_checkpoint_does_not_hold_is_refused(tmp_path: Path) -> None:
    def dangling_event(state: dict[str, Any]) -> None:
        state["queue"].append([SHORT_CUT_S + 0.5, 0, 10**9, "ir_event", {"$ref:event": "no-event"}])

    def dangling_transmission(state: dict[str, Any]) -> None:
        state["queue"].append([SHORT_CUT_S + 0.5, 1, 10**9, "tx_end", {"$ref:tx": 99}])

    def dangling_interface(state: dict[str, Any]) -> None:
        state["queue"].append(
            [SHORT_CUT_S + 0.5, 2, 10**9, "csma_attempt", {"$ref:iface": "iface:nobody:rf0"}]
        )

    def dangling_flow(state: dict[str, Any]) -> None:
        state["queue"].append(
            [SHORT_CUT_S + 0.5, 3, 10**9, "traffic_arrival", {"$ref:flow": "no-flow"}]
        )

    def negative_number(state: dict[str, Any]) -> None:
        state["queue"].append([SHORT_CUT_S + 0.5, 1, 10**9, "tx_end", {"$ref:tx": -1}])

    def no_reception(state: dict[str, Any]) -> None:
        state["receptions"][0]["transmission"] = {"$ref:tx": 10**6}

    for mutate in (
        dangling_event,
        dangling_transmission,
        dangling_interface,
        dangling_flow,
        negative_number,
        no_reception,
    ):
        hostile(tmp_path, mutate)


def test_an_event_of_a_kind_the_engine_does_not_handle_is_refused(tmp_path: Path) -> None:
    def plant(state: dict[str, Any]) -> None:
        state["queue"].append([SHORT_CUT_S + 0.5, 0, 10**9, "run_anything", None])

    hostile(tmp_path, plant)


def test_a_failure_reason_that_is_none_of_the_engines_is_refused(tmp_path: Path) -> None:
    def plant(state: dict[str, Any]) -> None:
        state["receptions"][0]["mac_failure"] = "NOT_A_REASON"

    hostile(tmp_path, plant)


def test_counts_that_differ_from_what_is_written_are_refused(tmp_path: Path) -> None:
    def too_many_on_air(state: dict[str, Any]) -> None:
        state["on_air"] = len(state["transmissions"]) + 1

    def too_many_in_flight(state: dict[str, Any]) -> None:
        state["in_flight"] = len(state["receptions"]) + 1

    for mutate in (too_many_on_air, too_many_in_flight):
        hostile(tmp_path, mutate)


def test_a_section_left_out_of_the_state_is_refused(tmp_path: Path) -> None:
    def drop(state: dict[str, Any]) -> None:
        del state["tracker"]

    hostile(tmp_path, drop)
