"""Tick-Batched Control Bridge (ADR-0005 / ADR-0009): the ``ControlStepHook`` over control plugins.

The bridge is the seam between the runner's virtual-time loop and the ``Control Policy Plugin``
instances a ``BuildPlan`` scheduled. At every decision instant it settles nothing by itself — the
runner has already advanced the engine there — and runs the stages of ``BuildPlan.control_dag``
in order, one batched plugin invocation per instance::

    sensing          spectrum_control          resource_schedule   routing
    └─ one on_tick_batch for every target of the instance's Control Scope ─┘

What one batch is
-----------------
A :class:`~wsim.contracts.TickBatchRequest` aggregating every target of the instance's scope at
``(sim_time_s, stage)``: the engine's read-only views, the state the platform holds for the
instance, an immutable snapshot of the ``Control Blackboard``, a deterministic sub-RNG seed per
target and the binding's parameters. The plugin answers with actions, updated state and
blackboard writes (:class:`~wsim.contracts.TickBatchResponse`).

* **Tick-batched**: 64 or 256 targets are one call, never one call per target.
* **State and RNG** — ``centralized`` mode hands the plugin one state under
  :data:`CENTRALIZED_STATE_KEY` and one RNG; ``per_target`` mode hands it an isolated state and
  an independent sub-RNG per target. The platform owns the state between ticks, and every batch
  draws its sub-streams afresh from ``(base_seed, instance, target, batch index)``, so what one
  target or one tick draws never depends on what any other drew.
* **Isolation** — the manifest's ``ExecutionIsolation`` decides where the plugin runs:
  :data:`in_process` on a watched thread, :data:`subprocess_ipc` in an isolated Python process
  (:class:`SubprocessPluginWorker`), :data:`shared_gpu_pool` on a bounded
  :class:`~wsim.contracts.GpuInferencePool`. Every mode evaluates the *same* request through the
  same :func:`invoke_tick_batch`, and every value that crosses a plugin is rebuilt from JSON
  types, so a policy behaves identically wherever it runs.
* **A policy that computes with a model** — one that offers ``bind_device`` — is handed the device
  the host has before its first batch, in every isolation (ADR-0016): CUDA where PyTorch reports it
  and the CPU elsewhere. The pool hands it to the instances it builds; this bridge, to the ones it
  builds itself, and the worker process to the one it hosts. The copy this bridge keeps only to
  answer the fallbacks of a pooled or isolated policy never computes a batch, and is handed the CPU
  instead, so that none of its weights sits on the device outside the pool's slots (ADR-0009).
  After the run :meth:`policy_models` says what each deciding instance was handed, and the runner
  writes it on the ``RunManifest``.

What the bridge does with an answer
-----------------------------------
Every write is checked against the plan's compile-time arbitration before it takes effect: a
``Control Knob`` on a target the instance does not own in ``BuildPlan.scoped_knob_owners``, or a
blackboard topic it does not own in ``BuildPlan.scoped_blackboard_owners``, raises
:class:`SingleWriterConflictError` and fails the run. Authorized knob writes become
``ScheduledKnobCommit`` objects dated ``sim_time_s + decision_delay_s`` (the ``Δt`` of the
plugin) that carry the knob's declared ``apply_boundary`` and ``dirty_graphs``; the engine then
applies each one at that boundary and recomputes the graphs it dirties.

Timeouts and fallbacks
----------------------
Each batch gets the plugin's ``timeout_ms`` of wall-clock time. A plugin that exceeds it, raises,
or loses its worker does not fail the run: the bridge takes the fallback action instead — the
plugin's own ``fallback_batch`` wherever the plugin is reachable, otherwise the platform's safe
hold (change nothing) — and records ``fallback_triggered=True`` with the reason
:data:`FALLBACK_REASON` in the ``ControlReplayEntry``. ``fallbacks`` keeps the diagnosis.

This module is also the isolated worker: ``python -m wsim.runtime.control_bridge --entrypoint
<module:attribute>`` speaks the JSON-line protocol described under :class:`SubprocessPluginWorker`.
"""

from __future__ import annotations

import argparse
import copy
import importlib
import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from wsim.compiler import knob_owner_key, validate_against_schema
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    ControlAction,
    ControlExecutionMode,
    ControlKnobSpec,
    ControlReplayEntry,
    ExecutionIsolation,
    FailureReasonCode,
    PluginBinding,
    PluginKind,
    PluginManifest,
    ResourceNotFoundError,
    ScheduledKnobCommit,
    SchemaValidationError,
    SemanticValidationError,
    SimViewSnapshot,
    SingleWriterConflictError,
    TriggerKind,
    TriggerPolicy,
    WsimError,
    canonical_json_bytes,
    sha256_canonical,
)
from wsim.contracts.errors import ControlTimeoutError
from wsim.contracts.ipc import TickBatchRequest, TickBatchResponse
from wsim.contracts.models import PolicyModelRecord
from wsim.contracts.protocols import (
    ControlPolicyPlugin,
    ControlStepHook,
    DeterministicRng,
    GpuInferencePool,
    SimulationEngineAdapter,
)
from wsim.runtime.blackboard import FrozenBlackboard, ScopedControlBlackboard
from wsim.store.rng import SeededRng, derive_stream_seed

if TYPE_CHECKING:  # ``wsim.gpu_pool`` imports this module: it is imported here only when needed
    from wsim.gpu_pool.device import ComputeDevice

__all__ = [
    "CENTRALIZED_STATE_KEY",
    "DEFAULT_CONTROL_FRAME_S",
    "FALLBACK_REASON",
    "ControlCalendar",
    "ControlFallback",
    "FallbackKind",
    "PluginWorkerError",
    "SubprocessPluginWorker",
    "TickBatchedControlBridge",
    "WindowedEventDetector",
    "WINDOWED_EVENTS",
    "commit_apply_time",
    "invoke_tick_batch",
    "load_entrypoint",
    "worker_main",
]

_logger = logging.getLogger(__name__)

#: The single key of ``target_states`` and ``target_rngs`` in ``centralized`` execution mode.
CENTRALIZED_STATE_KEY = "central"
#: ``fallback_reason`` of every fallback ``ControlReplayEntry``: the frozen control-fallback code.
FALLBACK_REASON = FailureReasonCode.CONTROL_TIMEOUT_FALLBACK.value
#: Frame of a ``frame_boundary`` trigger that states no ``interval_ms``: the control frame of the
#: reference engine (10 ms), i.e. the finest grid a control trigger may use by default.
DEFAULT_CONTROL_FRAME_S = 0.010
#: Version of the JSON-line protocol between the runner and an isolated worker.
WORKER_PROTOCOL = "wsim-control-worker/1"
#: Program of an isolated worker: the worker entry point of this module, started through ``-c``
#: so the module is executed once (``python -m`` would import it a second time as ``__main__``
#: because the ``wsim.runtime`` package already imports it).
WORKER_BOOTSTRAP = (
    "from wsim.runtime.control_bridge import worker_main; raise SystemExit(worker_main())"
)
#: Wall-clock budget for launching a worker and loading its plugin. It is deliberately generous —
#: a heavy ML plugin may legitimately spend tens of seconds importing its framework and initialising
#: its accelerator — and it is separate from ``timeout_ms``: a budget meant for a plugin's decision
#: must never be spent on starting a process (which on a loaded host can itself take a while).
DEFAULT_WORKER_STARTUP_TIMEOUT_S = 120.0
#: Grace periods of ``close()``: let a worker exit on its own, then terminate, then kill.
WORKER_SHUTDOWN_GRACE_S = 2.0
WORKER_KILL_GRACE_S = 2.0

#: Virtual-time tolerance: instants live on a nanosecond grid.
_EPS_S = 1e-9

#: What ``plugins`` may hold for a plugin: an instance, a class, or a factory.
PolicySource = ControlPolicyPlugin | Callable[[], ControlPolicyPlugin]


class PluginWorkerError(WsimError):
    """An isolated plugin worker could not serve a batch (it crashed, answered improperly, or the
    plugin it hosts raised and its own fallback did not answer either)."""

    error_code = "CONTROL_WORKER_FAILED"
    http_status = 500


# ---------------------------------------------------------------------------
# Values that cross a plugin
# ---------------------------------------------------------------------------


def _json_default(value: Any) -> Any:
    """Accept NumPy scalars and arrays; everything else is not data a plugin may return."""
    to_list = getattr(value, "tolist", None)
    if callable(to_list):
        return to_list()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _coerce_jsonable(value: Any) -> Any:
    """Fast-path JSON normalization matching ``json.loads(json.dumps(value))``."""
    if value is None or type(value) in (bool, int, float, str):
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, (str, int, float, bool)) and k is not None:
                raise TypeError(
                    f"keys must be str, int, float, bool or None, not {type(k).__name__}"
                )
            key = (
                k
                if type(k) is str
                else (
                    "null"
                    if k is None
                    else ("true" if k else "false")
                    if isinstance(k, bool)
                    else str(k)
                )
            )
            out[key] = _coerce_jsonable(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_coerce_jsonable(item) for item in value]
    to_list = getattr(value, "tolist", None)
    if callable(to_list):
        return _coerce_jsonable(to_list())
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def jsonable(value: Any, *, what: str) -> Any:
    """Rebuild ``value`` from JSON types only, as every isolation boundary transmits it.

    A policy answered in-process therefore gets back exactly what the same policy would return
    from a subprocess or a GPU pool, and the replay log can hold it.
    """
    try:
        return _coerce_jsonable(value)
    except (TypeError, ValueError) as error:
        raise SchemaValidationError(
            f"{what} is not JSON data, so it cannot cross an isolation boundary or be logged:"
            f" {error}",
            details={"reason": "not_json_data"},
        ) from error


def _as_mapping(value: Any, *, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SchemaValidationError(
            f"{what} must be a mapping", details={"reason": "not_a_mapping"}
        )
    return value


def normalized_actions(actions: Any, *, what: str) -> dict[str, ControlAction]:
    """Validate a plugin's ``actions_by_target`` and reduce every knob value to JSON data."""
    normalized: dict[str, ControlAction] = {}
    for key, action in _as_mapping(actions, what=what).items():
        if not isinstance(action, ControlAction):
            try:
                action = ControlAction.model_validate(action)
            except (ValueError, TypeError) as error:  # pydantic's ValidationError is a ValueError
                raise SchemaValidationError(
                    f"{what}['{key}'] is not a ControlAction: {error}",
                    details={"reason": "not_a_control_action", "target_key": str(key)},
                ) from error
        if action.target_id != key:
            raise SchemaValidationError(
                f"{what} is keyed by '{key}' but holds an action for target '{action.target_id}';"
                " an action must be filed under its own target_id",
                details={
                    "reason": "action_key_mismatch",
                    "target_key": str(key),
                    "target_id": action.target_id,
                },
            )
        normalized[action.target_id] = ControlAction(
            target_id=action.target_id,
            knob_writes={
                knob_id: jsonable(value, what=f"value of Control Knob '{knob_id}' on '{key}'")
                for knob_id, value in sorted(action.knob_writes.items())
            },
            reason=action.reason,
        )
    return dict(sorted(normalized.items()))


def make_tick_response(
    request: TickBatchRequest,
    actions: Any,
    updated_states: Any,
    blackboard_writes: Any,
    *,
    worker_slot_id: str = "",
) -> TickBatchResponse:
    """Validate what a plugin returned for ``request`` into the frozen response contract."""
    states = _as_mapping(updated_states, what="updated_states_by_target")
    return TickBatchResponse(
        request_id=request.request_id,
        actions_by_target=normalized_actions(actions, what="actions_by_target"),
        updated_states_by_target={
            str(key): jsonable(value, what=f"state of target '{key}'")
            for key, value in sorted(states.items(), key=lambda item: str(item[0]))
        },
        blackboard_writes=dict(
            _as_mapping(
                blackboard_writes,
                what="blackboard_writes (a mapping of target_id to {topic: value})",
            )
        ),
        worker_slot_id=worker_slot_id,
    )


def state_keys_of(request: TickBatchRequest) -> tuple[str, ...]:
    """The keys of ``target_states`` / ``target_rngs`` a batch carries for its execution mode."""
    if request.execution_mode is ControlExecutionMode.PER_TARGET:
        return tuple(sorted(request.target_views))
    return (CENTRALIZED_STATE_KEY,)


def rng_for(request: TickBatchRequest, key: str) -> DeterministicRng:
    """The deterministic sub-RNG of ``key`` (a target, or the centralized state) for one batch."""
    seed = request.target_rng_seeds.get(key)
    if seed is None:
        raise WsimError(
            f"TickBatchRequest {request.request_id} carries no RNG seed for '{key}'",
            details={"reason": "missing_target_rng_seed", "request_id": request.request_id},
        )
    return SeededRng(seed, f"control/{request.instance_id}/{key}")


def sub_stream_seed(base_seed: int, instance_id: str, key: str, batch_index: int) -> int:
    """Seed of the sub-RNG stream of ``key`` for the ``batch_index``-th batch of ``instance_id``.

    The stream key is the canonical JSON of the tuple, so no separator inside an instance or
    target id can alias another stream. A stream depends on nothing but these four values.
    """
    stream_key = canonical_json_bytes(["control", instance_id, key, batch_index]).decode("utf-8")
    return derive_stream_seed(base_seed, stream_key)


def invoke_tick_batch(plugin: ControlPolicyPlugin, request: TickBatchRequest) -> TickBatchResponse:
    """Run ``plugin`` on ``request``: the one mapping of a ``TickBatchRequest`` onto the
    ``ControlPolicyPlugin.on_tick_batch`` contract.

    Every isolation mode calls a plugin through this function, so in-process, subprocess and
    pooled execution hand the plugin the same views, the same copies of its state, the same
    frozen blackboard, the same seeded RNGs and the same parameters.
    """
    keys = state_keys_of(request)
    views = dict(sorted(request.target_views.items()))
    states = {key: copy.deepcopy(request.target_states.get(key, {})) for key in keys}
    rngs = {key: rng_for(request, key) for key in keys}
    actions, updated_states, blackboard_writes = plugin.on_tick_batch(
        request.sim_time_s,
        views,
        states,
        FrozenBlackboard(request.blackboard_snapshot),
        rngs,
        copy.deepcopy(request.params),
    )
    return make_tick_response(request, actions, updated_states, blackboard_writes)


def commit_apply_time(sim_time_s: float, decision_delay_s: float) -> float:
    """When a knob write decided at ``sim_time_s`` falls due: ``sim_time_s + Δt`` on the
    nanosecond grid."""
    return round(sim_time_s + decision_delay_s, 9)


# ---------------------------------------------------------------------------
# Calling a plugin with a wall-clock budget
# ---------------------------------------------------------------------------


class _TimedOut(Exception):
    """The call did not return within its wall-clock budget."""


def _call_with_budget(
    action: Callable[[], Any], budget_s: float, name: str
) -> tuple[Any, BaseException | None]:
    """Run ``action`` on a daemon thread and wait at most ``budget_s``.

    Returns ``(result, None)`` or ``(None, error)``, where ``error`` is a :class:`_TimedOut`
    when the budget ran out. A call that overruns is abandoned, never joined: Python cannot stop
    a thread, which is exactly why a plugin that may hang belongs in ``subprocess_ipc``.
    """
    box: list[Any] = []
    done = threading.Event()

    def run() -> None:
        try:
            box.append((True, action()))
        except BaseException as error:  # the plugin's failure must reach the runner thread
            box.append((False, error))
        finally:
            done.set()

    threading.Thread(target=run, name=f"wsim-control-{name}", daemon=True).start()
    if not done.wait(budget_s):
        return None, _TimedOut(f"did not answer within {budget_s * 1000.0:g} ms")
    ok, payload = box[0]
    return (payload, None) if ok else (None, payload)


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


# ---------------------------------------------------------------------------
# Plugin implementations
# ---------------------------------------------------------------------------


def instantiate(source: Any, *, what: str) -> ControlPolicyPlugin:
    """Turn a plugin class, factory or instance into a ``ControlPolicyPlugin`` instance."""
    candidate: Any
    try:
        if isinstance(source, type) or (callable(source) and not hasattr(source, "on_tick_batch")):
            candidate = source()
        else:
            candidate = source
    except Exception as error:
        raise ResourceNotFoundError(
            f"{what} could not be instantiated: {_describe(error)}",
            details={"reason": "plugin_instantiation_failed", "exception": type(error).__name__},
        ) from error
    if not (
        callable(getattr(candidate, "on_tick_batch", None))
        and callable(getattr(candidate, "fallback_batch", None))
    ):
        raise SemanticValidationError(
            f"{what} does not implement the ControlPolicyPlugin contract: it needs"
            " on_tick_batch() and fallback_batch()",
            details={"reason": "not_a_control_policy_plugin"},
        )
    plugin: ControlPolicyPlugin = candidate
    return plugin


def load_entrypoint(entrypoint: str) -> ControlPolicyPlugin:
    """Import ``"module:attribute"`` and return the ``ControlPolicyPlugin`` it names.

    ``attribute`` may be a plugin class (instantiated without arguments), a factory, or an
    instance. Anything that cannot be imported or built is a :class:`ResourceNotFoundError`.
    """
    module_name, separator, attribute = entrypoint.partition(":")
    path = [part for part in attribute.split(".") if part]
    if not module_name or not separator or not path:
        raise ResourceNotFoundError(
            f"plugin entrypoint '{entrypoint}' is not of the form 'module:attribute'",
            details={"reason": "invalid_entrypoint", "entrypoint": entrypoint},
        )
    target: Any = None
    try:
        target = importlib.import_module(module_name)
        for part in path:
            target = getattr(target, part)
    except Exception as error:
        raise ResourceNotFoundError(
            f"plugin entrypoint '{entrypoint}' could not be loaded: {_describe(error)}",
            details={
                "reason": "entrypoint_not_loadable",
                "entrypoint": entrypoint,
                "exception": type(error).__name__,
            },
        ) from error
    return instantiate(target, what=f"plugin entrypoint '{entrypoint}'")


# ---------------------------------------------------------------------------
# Triggers: the decision calendar
# ---------------------------------------------------------------------------


def trigger_period_s(trigger: TriggerPolicy) -> float:
    """Grid period of a trigger in seconds.

    ``periodic`` and ``frame_boundary`` use ``interval_ms``; a frame trigger without one uses the
    control frame. A ``windowed_event`` is *polled* on a window grid: ``interval_ms`` when given,
    otherwise its own ``min_cooldown_ms``.
    """
    interval_ms = trigger.interval_ms
    if trigger.kind is TriggerKind.WINDOWED_EVENT:
        if interval_ms is not None:
            return interval_ms / 1000.0
        cooldown = trigger.min_cooldown_ms
        if cooldown is None:  # unreachable: the compiler rejects a windowed event without one
            raise SemanticValidationError(
                "a windowed_event trigger needs min_cooldown_ms",
                details={"trigger_kind": trigger.kind.value},
            )
        return cooldown / 1000.0
    if interval_ms is not None:
        return interval_ms / 1000.0
    if trigger.kind is TriggerKind.FRAME_BOUNDARY:
        return DEFAULT_CONTROL_FRAME_S
    raise SemanticValidationError(
        "a periodic trigger needs interval_ms", details={"trigger_kind": trigger.kind.value}
    )


def _grid_point(step_s: float, index: int) -> float:
    return round(index * step_s, 9)


def _next_grid_point(step_s: float, after_s: float, *, include_start: bool) -> float:
    """The first multiple of ``step_s`` beyond ``after_s`` (``0.0`` itself when allowed)."""
    if include_start and after_s <= 0.0:
        return 0.0
    index = math.floor(after_s / step_s) + 1
    candidate = _grid_point(step_s, index)
    while candidate <= after_s + _EPS_S:
        index += 1
        candidate = _grid_point(step_s, index)
    return candidate


def _grid_point_at_or_after(step_s: float, not_before_s: float) -> float:
    index = max(math.ceil(not_before_s / step_s - _EPS_S), 0)
    candidate = _grid_point(step_s, index)
    while candidate < not_before_s - _EPS_S:
        index += 1
        candidate = _grid_point(step_s, index)
    return candidate


def _on_grid(instant_s: float, step_s: float) -> bool:
    if instant_s < -_EPS_S:
        return False
    position = instant_s / step_s
    return abs(position - round(position)) <= 1e-6


@dataclass
class _TriggerState:
    kind: TriggerKind
    step_s: float
    cooldown_s: float
    last_fired: float | None = None


class ControlCalendar:
    """The decision instants of a plan's control bindings, on their trigger grids.

    Every binding fires on a grid: ``periodic`` and ``frame_boundary`` at each of their periods,
    a ``windowed_event`` at each window. An instant of the plan is any grid point of any binding
    that lies strictly inside ``[0, duration_s)`` — the start of the scenario included, its end
    excluded, because a decision at the very end could never take effect.

    A windowed event is also bounded by its cooldown: once fired, an instance is not even polled
    until ``min_cooldown_ms`` have passed, so it can never run faster than that. The calendar
    does not know *whether* an event holds; it reports which instances are :meth:`due` at an
    instant and is told through :meth:`mark_fired` which of them ran. The live bridge and the
    ``ACTION_LOG_REPLAY`` hook share it, so both pause the engine at exactly the same instants.
    """

    def __init__(self, triggers: Mapping[str, TriggerPolicy], *, duration_s: float) -> None:
        self._states: dict[str, _TriggerState] = {}
        for instance_id, trigger in triggers.items():
            cooldown_s = trigger.min_cooldown_ms or 0.0
            self._states[instance_id] = _TriggerState(
                kind=trigger.kind,
                step_s=trigger_period_s(trigger),
                cooldown_s=cooldown_s / 1000.0
                if trigger.kind is TriggerKind.WINDOWED_EVENT
                else 0.0,
            )
        self._duration_s = duration_s

    @classmethod
    def for_plan(cls, plan: BuildPlan) -> ControlCalendar:
        """The calendar of every ``CONTROL_POLICY`` instance the plan's control DAG schedules."""
        bindings = plan.expanded_scenario.plugin_bindings
        triggers: dict[str, TriggerPolicy] = {}
        for slot in plan.control_dag:
            for instance_id in slot.instance_ids:
                trigger = bindings[instance_id].trigger
                if trigger is None:  # unreachable: the compiler rejects a control binding without
                    raise SemanticValidationError(
                        f"control policy binding '{instance_id}' declares no TriggerPolicy",
                        details={"instance_id": instance_id},
                    )
                triggers[instance_id] = trigger
        return cls(triggers, duration_s=plan.expanded_scenario.duration_s)

    @property
    def instance_ids(self) -> tuple[str, ...]:
        return tuple(self._states)

    def period_s(self, instance_id: str) -> float:
        return self._states[instance_id].step_s

    def next_instant(self, after_s: float, *, started: bool) -> float | None:
        """The next decision instant beyond ``after_s``, or ``None`` when the scenario is over.

        ``started`` says whether an instant has already been served: only the very first may be
        ``0.0``.
        """
        best: float | None = None
        for state in self._states.values():
            not_before = after_s
            if state.cooldown_s and state.last_fired is not None:
                not_before = max(after_s, state.last_fired + state.cooldown_s)
            if not_before > after_s + _EPS_S:
                # The cooldown, not the cursor, is what binds: its end is an allowed instant.
                candidate = _grid_point_at_or_after(state.step_s, not_before)
            else:
                candidate = _next_grid_point(state.step_s, after_s, include_start=not started)
            inside = candidate < self._duration_s - _EPS_S
            if inside and (best is None or candidate < best):
                best = candidate
        return best

    def due(self, instant_s: float) -> frozenset[str]:
        """The instances whose trigger is due to run (or be polled) at ``instant_s``."""
        due: set[str] = set()
        for instance_id, state in self._states.items():
            if not _on_grid(instant_s, state.step_s):
                continue
            if (
                state.cooldown_s
                and state.last_fired is not None
                and instant_s - state.last_fired < state.cooldown_s - _EPS_S
            ):
                continue
            due.add(instance_id)
        return frozenset(due)

    def mark_fired(self, instance_id: str, instant_s: float) -> None:
        """Record that ``instance_id`` ran at ``instant_s``."""
        self._states[instance_id].last_fired = instant_s


# ---------------------------------------------------------------------------
# Windowed events
# ---------------------------------------------------------------------------

WindowedEventDetector = Callable[[Mapping[str, SimViewSnapshot], Mapping[str, Any]], bool]
"""``(target views of the instance, binding params) -> whether the named event holds``."""


def _metric(view: SimViewSnapshot, name: str) -> float | None:
    value = view.node_metrics.get(name)
    return None if value is None else float(value)


def _threshold(params: Mapping[str, Any], name: str, default: float) -> float:
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SemanticValidationError(
            f"windowed event parameter '{name}' must be a number, found {value!r}",
            details={"reason": "invalid_event_parameter", "parameter": name},
        )
    return float(value)


def _observable(params: Mapping[str, Any]) -> str:
    name = params.get("event_observable")
    if not isinstance(name, str) or not name:
        raise SemanticValidationError(
            "this windowed event needs binding parameter 'event_observable': the observable"
            " (a key of SimViewSnapshot.node_metrics) it watches",
            details={"reason": "invalid_event_parameter", "parameter": "event_observable"},
        )
    return name


def _jamming_detected(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
    """Interference at or above the noise floor (by default) at some target: ``I/N`` in dB."""
    margin_db = _threshold(params, "event_i_over_n_db", 0.0)

    def holds(view: SimViewSnapshot) -> bool:
        interference, noise = _metric(view, "interference_dbm"), _metric(view, "noise_dbm")
        return interference is not None and noise is not None and interference - noise >= margin_db

    return any(holds(view) for view in views.values())


def _sinr_below(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
    """The most recent SINR of some target is below ``event_sinr_threshold_db``."""
    threshold_db = _threshold(params, "event_sinr_threshold_db", 0.0)
    return any(
        (sinr := _metric(view, "sinr_db")) is not None and sinr < threshold_db
        for view in views.values()
    )


def _error_ratio_above(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
    """The adjudication error ratio of some target exceeds ``event_per_threshold``."""
    threshold = _threshold(params, "event_per_threshold", 0.1)
    return any(
        (ratio := _metric(view, "packet_error_ratio")) is not None and ratio > threshold
        for view in views.values()
    )


def _observable_above(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
    name, threshold = _observable(params), _threshold(params, "event_threshold", 0.0)
    return any(
        (value := _metric(view, name)) is not None and value >= threshold for view in views.values()
    )


def _observable_below(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
    name, threshold = _observable(params), _threshold(params, "event_threshold", 0.0)
    return any(
        (value := _metric(view, name)) is not None and value < threshold for view in views.values()
    )


def _jamming_decision(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
    """A jamming decision is called for in every window of the instance.

    Whether anything actually changes is the policy's own decision, made from the ``Control
    Blackboard`` — the estimates a sensing stage publishes — which a detector cannot see: the
    detectors are handed the engine's views and the binding's parameters only. So this event holds
    whenever the instance has at least one target view, and the trigger's ``min_cooldown_ms`` is
    what bounds how often the policy runs. It is the event the ``wsim.red-blue-jamming`` preset
    binds its ``jam.reactive`` controller with.
    """
    del params
    return bool(views)


#: Events a ``windowed_event`` trigger may name without further declaration. Thresholds come from
#: the binding's ``params`` (so a plugin using one must declare them in its ``config_schema``).
WINDOWED_EVENTS: dict[str, WindowedEventDetector] = {
    "jamming_detected": _jamming_detected,
    "jamming_decision": _jamming_decision,
    "sinr_window_below_threshold": _sinr_below,
    "packet_error_ratio_above_threshold": _error_ratio_above,
    "observable_above_threshold": _observable_above,
    "observable_below_threshold": _observable_below,
}


# ---------------------------------------------------------------------------
# Isolated worker process: ``python -m wsim.runtime.control_bridge``
# ---------------------------------------------------------------------------


def _encode(envelope: Mapping[str, Any]) -> str:
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False) + "\n"


def _decode(line: str) -> dict[str, Any] | None:
    """Parse one protocol line; anything that is not a JSON object is noise and is skipped."""
    try:
        envelope = json.loads(line)
    except ValueError:
        return None
    return envelope if isinstance(envelope, dict) else None


def _serve(entrypoint: str) -> int:
    """The worker's main loop. Protocol envelopes go out on the parent's ``stdout`` pipe; the
    plugin's own output is diverted to ``stderr`` so it can never corrupt the protocol."""
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    exit_code = 0
    with os.fdopen(protocol_fd, "w", encoding="utf-8", buffering=1) as wire:

        def send(envelope: Mapping[str, Any]) -> None:
            wire.write(_encode(envelope))

        try:
            plugin = load_entrypoint(entrypoint)
            # A policy that computes with a model takes the device of this host here too, in the
            # process that will compute its batches.
            from wsim.gpu_pool.device import model_compute_device
            from wsim.gpu_pool.model_policy import hand_device

            hand_device(plugin, model_compute_device())
        except WsimError as error:
            send(
                {
                    "type": "error",
                    "stage": "load",
                    "error_code": error.error_code,
                    "error": error.message,
                }
            )
            return 2
        send({"type": "ready", "protocol": WORKER_PROTOCOL, "pid": os.getpid()})
        for line in sys.stdin:
            envelope = _decode(line)
            if envelope is None:
                continue
            if envelope.get("type") == "shutdown":
                break
            if envelope.get("type") != "tick":
                send({"type": "error", "stage": "protocol", "error": "unknown envelope"})
                continue
            exit_code = _serve_tick(plugin, envelope.get("request"), send) or exit_code
    return exit_code


def _serve_tick(
    plugin: ControlPolicyPlugin, payload: Any, send: Callable[[Mapping[str, Any]], None]
) -> int:
    """Answer one ``tick`` envelope: the plugin's response, or its own fallback action."""
    request_id = str(payload.get("request_id", "")) if isinstance(payload, dict) else ""
    try:
        request = TickBatchRequest.model_validate(payload)
    except ValueError as error:
        send({"type": "error", "stage": "protocol", "request_id": request_id, "error": str(error)})
        return 0
    try:
        response = invoke_tick_batch(plugin, request)
    except Exception as error:
        # The plugin failed inside its own process. Its fallback is a pure function of the tick,
        # so it is answered here, where the plugin lives; if it fails too the runner falls back.
        try:
            actions = normalized_actions(
                plugin.fallback_batch(
                    request.sim_time_s, tuple(sorted(request.target_views)), FALLBACK_REASON
                ),
                what="fallback actions",
            )
        except Exception as fallback_error:
            send(
                {
                    "type": "error",
                    "stage": "plugin",
                    "request_id": request.request_id,
                    "error": _describe(error),
                    "fallback_error": _describe(fallback_error),
                }
            )
            return 0
        send(
            {
                "type": "fallback",
                "request_id": request.request_id,
                "error": _describe(error),
                "actions": {
                    target_id: action.model_dump(mode="json")
                    for target_id, action in actions.items()
                },
            }
        )
        return 0
    send(
        {
            "type": "response",
            "request_id": response.request_id,
            "response": response.model_dump(mode="json"),
        }
    )
    return 0


def worker_main(argv: Sequence[str] | None = None) -> int:
    """Entry point of an isolated worker: ``python -m wsim.runtime.control_bridge``."""
    parser = argparse.ArgumentParser(
        prog="python -m wsim.runtime.control_bridge",
        description="Host one ControlPolicyPlugin behind the wsim JSON-line worker protocol.",
    )
    parser.add_argument(
        "--entrypoint",
        required=True,
        help="'module:attribute' naming the plugin class, factory or instance to host.",
    )
    options = parser.parse_args(list(argv) if argv is not None else None)
    return _serve(str(options.entrypoint))


class SubprocessPluginWorker:
    """One ``ControlPolicyPlugin`` hosted in a separate, isolated Python process.

    The worker is started as ``[sys.executable, "-P", "-X", "utf8", "-c", WORKER_BOOTSTRAP,
    "--entrypoint", entrypoint]`` — a fixed argument vector, never a shell — with the runner's
    import path forwarded, and speaks one JSON object per line over the two stdio pipes::

        runner -> worker   {"type": "tick", "request": <TickBatchRequest>}
        worker -> runner   {"type": "ready", "protocol": ..., "pid": <os.getpid()>}
                           {"type": "response", "request_id": ..., "response": <TickBatchResponse>}
                           {"type": "fallback", "request_id": ..., "actions": {target: action}}
                           {"type": "error", "stage": "load" | "plugin" | "protocol", ...}
        runner -> worker   {"type": "shutdown"}   (or closing stdin)

    The worker holds no authority of its own: every request carries the state, the blackboard
    snapshot and the RNG seeds it needs, so a worker that hangs or dies can be replaced without
    losing anything. Timings are two separate budgets: starting the process and loading the
    plugin (:data:`DEFAULT_WORKER_STARTUP_TIMEOUT_S`), and then ``timeout_ms`` per request,
    counted from the moment the request was written. A request that overruns gets its worker
    killed; the next request starts a fresh one. ``close()`` always reaps the process.
    """

    def __init__(
        self,
        entrypoint: str,
        *,
        startup_timeout_s: float = DEFAULT_WORKER_STARTUP_TIMEOUT_S,
        python_executable: str | None = None,
    ) -> None:
        if startup_timeout_s <= 0.0:
            raise ValueError("startup_timeout_s must be positive")
        self.entrypoint = entrypoint
        self._startup_timeout_s = startup_timeout_s
        self._python = python_executable or sys.executable
        self._process: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._condition = threading.Condition()
        self._inbox: list[dict[str, Any]] = []
        self._eof = False
        self._pid: int | None = None
        self._closed = False
        self.noise_lines = 0
        #: How many times a fresh process was started for this worker.
        self.starts = 0

    def __repr__(self) -> str:
        state = "stopped" if self._process is None else f"pid {self._process.pid}"
        return f"{type(self).__name__}({self.entrypoint!r}, {state})"

    # -- lifecycle -------------------------------------------------------------

    @property
    def pid(self) -> int | None:
        """OS process id of the worker as it reported it, or ``None`` while it is not running."""
        return self._pid

    @property
    def alive(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def start(self) -> None:
        """Start the worker and wait until it has loaded its plugin (idempotent while it runs)."""
        if self._closed:
            raise PluginWorkerError(
                f"plugin worker for '{self.entrypoint}' was closed and cannot be started again",
                details={"reason": "worker_closed", "entrypoint": self.entrypoint},
            )
        if self.alive:
            return
        self._release()
        try:
            # A fixed argument vector with shell=False: nothing here is ever interpreted.
            process = subprocess.Popen(
                [
                    self._python,
                    "-P",  # do not prepend the working directory to the import path
                    "-X",
                    "utf8",  # the pipe protocol and the plugin's I/O are UTF-8 whatever the locale
                    "-c",
                    WORKER_BOOTSTRAP,
                    "--entrypoint",
                    self.entrypoint,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,  # inherited: the plugin's own diagnostics stay visible
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=_worker_environment(),
                shell=False,
            )
        except OSError as error:
            raise PluginWorkerError(
                f"plugin worker for '{self.entrypoint}' could not be started: {error}",
                details={"reason": "start_failed", "entrypoint": self.entrypoint},
            ) from error
        self._process = process
        self._pid = None
        self._eof = False
        self.noise_lines = 0
        self.starts += 1
        self._reader = threading.Thread(
            target=self._pump, name=f"wsim-control-reader-{process.pid}", daemon=True
        )
        self._reader.start()
        self._handshake()

    def _handshake(self) -> None:
        """Wait for the worker to report ``ready``, or to explain why it cannot."""
        envelope = self._first_envelope(self._startup_timeout_s)
        if envelope is None:
            process = self._process
            exited = self._eof
            code = None if process is None else process.poll()
            self._release()
            if exited:
                raise PluginWorkerError(
                    f"plugin worker for '{self.entrypoint}' exited before it reported ready"
                    + (f" (exit code {code})" if code is not None else ""),
                    details={
                        "reason": "start_failed",
                        "entrypoint": self.entrypoint,
                        "exit_code": code,
                    },
                )
            raise PluginWorkerError(
                f"plugin worker for '{self.entrypoint}' did not start within"
                f" {self._startup_timeout_s:g} s",
                details={"reason": "start_timeout", "entrypoint": self.entrypoint},
            )
        if envelope.get("type") != "ready":
            self._release()
            raise PluginWorkerError(
                f"plugin worker for '{self.entrypoint}' failed to load its plugin:"
                f" {envelope.get('error', 'unknown error')}",
                details={
                    "reason": "load_failed",
                    "entrypoint": self.entrypoint,
                    "stage": envelope.get("stage"),
                },
            )
        process = self._process
        pid = envelope.get("pid")
        if not isinstance(pid, int) and process is not None:
            pid = process.pid
        self._pid = int(pid) if isinstance(pid, int) else None

    def _first_envelope(self, budget_s: float) -> dict[str, Any] | None:
        deadline = time.monotonic() + budget_s
        with self._condition:
            while not self._inbox and not self._eof:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return None
                self._condition.wait(remaining)
            return self._inbox.pop(0) if self._inbox else None

    # -- requests --------------------------------------------------------------

    def submit(self, request: TickBatchRequest, *, timeout_s: float) -> TickBatchResponse:
        """Send ``request`` and wait at most ``timeout_s`` for the plugin's response.

        Raises :class:`ControlTimeoutError` when the plugin does not answer in time (its worker
        is killed) and :class:`PluginWorkerError` when the worker dies, answers improperly, or
        the plugin it hosts raised — in which case ``details["fallback_actions"]`` carries the
        plugin's own fallback action when it produced one.
        """
        if timeout_s <= 0.0:
            raise ValueError("timeout_s must be positive")
        self.start()
        process = self._process
        assert process is not None and process.stdin is not None
        try:
            process.stdin.write(
                _encode({"type": "tick", "request": request.model_dump(mode="json")})
            )
            process.stdin.flush()
        except (OSError, ValueError) as error:
            self._release()
            raise PluginWorkerError(
                f"plugin worker for '{self.entrypoint}' is no longer reading: {error}",
                details={"reason": "worker_crashed", "entrypoint": self.entrypoint},
            ) from error
        envelope = self._await(request.request_id, timeout_s)
        if envelope is None:
            if self._eof:
                self._release()
                raise PluginWorkerError(
                    f"plugin worker for '{self.entrypoint}' exited while serving"
                    f" {request.request_id}",
                    details={
                        "reason": "worker_crashed",
                        "entrypoint": self.entrypoint,
                        "request_id": request.request_id,
                    },
                )
            self._release()  # a hung plugin owns that process: it has to go
            raise ControlTimeoutError(
                f"plugin worker for '{self.entrypoint}' did not answer {request.request_id} within"
                f" {timeout_s * 1000.0:g} ms",
                details={
                    "request_id": request.request_id,
                    "instance_id": request.instance_id,
                    "sim_time_s": request.sim_time_s,
                    "timeout_ms": request.timeout_ms,
                },
            )
        return self._unwrap(envelope, request)

    def _await(self, request_id: str, budget_s: float) -> dict[str, Any] | None:
        deadline = time.monotonic() + budget_s
        with self._condition:
            while True:
                for index, envelope in enumerate(self._inbox):
                    if envelope.get("request_id") == request_id:
                        return self._inbox.pop(index)
                if self._eof:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return None
                self._condition.wait(remaining)

    def _unwrap(self, envelope: dict[str, Any], request: TickBatchRequest) -> TickBatchResponse:
        kind = envelope.get("type")
        if kind == "response":
            try:
                response = TickBatchResponse.model_validate(envelope.get("response"))
            except ValueError as error:
                raise PluginWorkerError(
                    f"plugin worker for '{self.entrypoint}' sent a malformed TickBatchResponse:"
                    f" {error}",
                    details={"reason": "invalid_response", "request_id": request.request_id},
                ) from error
            if response.request_id != request.request_id:
                raise PluginWorkerError(
                    f"plugin worker for '{self.entrypoint}' answered {request.request_id} with"
                    f" the id {response.request_id!r}",
                    details={"reason": "invalid_response", "request_id": request.request_id},
                )
            return response
        if kind == "fallback":
            raise PluginWorkerError(
                f"the plugin hosted for '{self.entrypoint}' raised on {request.request_id}:"
                f" {envelope.get('error', '')}",
                details={
                    "reason": "plugin_raised",
                    "request_id": request.request_id,
                    "fallback_actions": normalized_actions(
                        envelope.get("actions", {}), what="fallback actions"
                    ),
                },
            )
        raise PluginWorkerError(
            f"plugin worker for '{self.entrypoint}' failed serving {request.request_id}:"
            f" {envelope.get('error', 'unknown error')}",
            details={
                "reason": "plugin_raised"
                if envelope.get("stage") == "plugin"
                else "protocol_error",
                "stage": envelope.get("stage"),
                "request_id": request.request_id,
            },
        )

    # -- reading the worker's output -------------------------------------------

    def _pump(self) -> None:
        """Reader thread: move protocol envelopes from the worker's stdout into the inbox."""
        process = self._process
        assert process is not None and process.stdout is not None
        try:
            for line in process.stdout:
                envelope = _decode(line)
                if envelope is None:
                    if line.strip():
                        self.noise_lines += 1
                    continue
                with self._condition:
                    self._inbox.append(envelope)
                    self._condition.notify_all()
        except (OSError, ValueError):
            pass  # the pipe closed under us: the worker is gone, which EOF reports below
        finally:
            with self._condition:
                self._eof = True
                self._condition.notify_all()

    def _release(self) -> None:
        """Stop the worker at once (kill, reap) and forget it."""
        process, self._process = self._process, None
        self._pid = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.kill()
        process.wait()
        self._join_reader()

    def _join_reader(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=WORKER_KILL_GRACE_S)
        with self._condition:
            self._inbox.clear()
            self._eof = True

    def close(self) -> None:
        """Shut the worker down and reap it. Idempotent; safe on a worker that was never started."""
        self._closed = True
        process, self._process = self._process, None
        self._pid = None
        if process is None:
            return
        try:
            if process.poll() is None and process.stdin is not None:
                try:
                    process.stdin.write(_encode({"type": "shutdown"}))
                    process.stdin.flush()
                except (OSError, ValueError):
                    pass
            if process.stdin is not None:
                process.stdin.close()
            if process.poll() is None:
                try:
                    process.wait(timeout=WORKER_SHUTDOWN_GRACE_S)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=WORKER_KILL_GRACE_S)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        finally:
            self._join_reader()


def _worker_environment() -> dict[str, str]:
    """The runner's environment, with its import path forwarded so the worker resolves the
    plugin exactly as the runner would."""
    environment = dict(os.environ)
    entries: list[str] = []
    for entry in sys.path:
        resolved = os.getcwd() if entry in ("", ".") else entry
        if resolved and (not entries or entries[-1] != resolved):
            entries.append(resolved)
    inherited = environment.get("PYTHONPATH", "")
    parts = [*entries, *(part for part in inherited.split(os.pathsep) if part)]
    if parts:
        environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(parts))
    return environment


# ---------------------------------------------------------------------------
# Executors: where a batch runs
# ---------------------------------------------------------------------------


class FallbackKind(StrEnum):
    """Why one batch was answered by a fallback action instead of the plugin."""

    TIMEOUT = "timeout"
    PLUGIN_ERROR = "plugin_error"
    WORKER_CRASHED = "worker_crashed"
    INVALID_RESPONSE = "invalid_response"
    WORKER_UNAVAILABLE = "worker_unavailable"


@dataclass(frozen=True)
class ControlFallback:
    """Diagnosis of one fallback: the replay entry records only that a fallback happened."""

    sim_time_s: float
    instance_id: str
    kind: FallbackKind
    detail: str
    #: ``True`` when the plugin's own ``fallback_batch`` was unreachable and the platform's safe
    #: hold (change nothing) stood in for it.
    held: bool
    action_count: int


class _BatchFailure(Exception):
    """A batch did not produce a plugin response; ``actions`` holds a fallback already computed."""

    def __init__(
        self, kind: FallbackKind, detail: str, actions: dict[str, ControlAction] | None = None
    ) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.actions = actions


class _Executor:
    """Runs the batches of one instance under its isolation and provides its fallback."""

    def __init__(self, fallback_plugin: ControlPolicyPlugin | None) -> None:
        self._fallback_plugin = fallback_plugin

    def run(self, request: TickBatchRequest, timeout_s: float) -> TickBatchResponse:
        raise NotImplementedError

    def fallback(
        self, request: TickBatchRequest, timeout_s: float
    ) -> dict[str, ControlAction] | None:
        """The plugin's own ``fallback_batch``, or ``None`` when no plugin here can provide it."""
        plugin = self._fallback_plugin
        if plugin is None:
            return None
        result, error = _call_with_budget(
            lambda: plugin.fallback_batch(
                request.sim_time_s, tuple(sorted(request.target_views)), FALLBACK_REASON
            ),
            timeout_s,
            f"{request.instance_id}-fallback",
        )
        if error is not None:
            return None
        return normalized_actions(result, what=f"fallback actions of '{request.instance_id}'")

    def close(self) -> None:
        raise NotImplementedError


class _InProcessExecutor(_Executor):
    """``in_process``: the plugin runs on a watched thread of the runner."""

    def __init__(self, plugin: ControlPolicyPlugin) -> None:
        super().__init__(plugin)
        self._plugin = plugin

    def run(self, request: TickBatchRequest, timeout_s: float) -> TickBatchResponse:
        result, error = _call_with_budget(
            lambda: invoke_tick_batch(self._plugin, request), timeout_s, request.instance_id
        )
        if error is None:
            response: TickBatchResponse = result
            return response
        timed_out = isinstance(error, (_TimedOut, ControlTimeoutError))
        raise _BatchFailure(
            FallbackKind.TIMEOUT if timed_out else FallbackKind.PLUGIN_ERROR,
            str(error) if timed_out else _describe(error),
        ) from error

    def close(self) -> None:
        return None


class _WorkerHost:
    """The one subprocess behind every instance of a plugin, and whether it may be relaunched."""

    def __init__(self, worker: SubprocessPluginWorker) -> None:
        self.worker = worker
        self.broken: str | None = None

    def close(self) -> None:
        self.worker.close()


class _SubprocessExecutor(_Executor):
    """``subprocess_ipc``: the plugin runs in :class:`SubprocessPluginWorker`'s process."""

    def __init__(self, host: _WorkerHost, fallback_plugin: ControlPolicyPlugin | None) -> None:
        super().__init__(fallback_plugin)
        self._host = host

    def run(self, request: TickBatchRequest, timeout_s: float) -> TickBatchResponse:
        if self._host.broken is not None:
            raise _BatchFailure(
                FallbackKind.WORKER_UNAVAILABLE,
                f"the plugin worker was not relaunched after {self._host.broken}",
            )
        try:
            return self._host.worker.submit(request, timeout_s=timeout_s)
        except ControlTimeoutError as error:
            raise _BatchFailure(FallbackKind.TIMEOUT, error.message) from error
        except PluginWorkerError as error:
            reason = str(error.details.get("reason"))
            if reason in {"start_timeout", "start_failed", "load_failed"}:
                # Relaunching would fail the same way at every later tick: stop trying.
                self._host.broken = error.message
            raise _BatchFailure(
                _FALLBACK_KINDS.get(reason, FallbackKind.WORKER_CRASHED),
                error.message,
                error.details.get("fallback_actions"),
            ) from error

    def close(self) -> None:
        self._host.close()


_FALLBACK_KINDS: dict[str, FallbackKind] = {
    "plugin_raised": FallbackKind.PLUGIN_ERROR,
    "invalid_response": FallbackKind.INVALID_RESPONSE,
    "protocol_error": FallbackKind.INVALID_RESPONSE,
}

#: The isolations under which a policy's batches are computed somewhere other than by the copy the
#: bridge builds from its implementation: in the pool's own instance, or in the worker process.
#: That copy then answers the fallbacks alone.
_DECIDED_ELSEWHERE = (ExecutionIsolation.SUBPROCESS_IPC, ExecutionIsolation.SHARED_GPU_POOL)


class _PooledExecutor(_Executor):
    """``shared_gpu_pool``: the batch is served by a bounded ``GpuInferencePool``."""

    def __init__(self, pool: GpuInferencePool, fallback_plugin: ControlPolicyPlugin | None) -> None:
        super().__init__(fallback_plugin)
        self._pool = pool

    def run(self, request: TickBatchRequest, timeout_s: float) -> TickBatchResponse:
        # Delegate directly to the pool (which bounds waiting via request.timeout_ms) instead of
        # spawning a brand-new OS thread on every control tick.
        del timeout_s
        try:
            return self._pool.submit_batch(request)
        except ControlTimeoutError as error:
            raise _BatchFailure(FallbackKind.TIMEOUT, str(error)) from error
        except Exception as error:
            raise _BatchFailure(FallbackKind.PLUGIN_ERROR, _describe(error)) from error

    def close(self) -> None:
        return None  # the pool is shared by every runner that holds it: never closed here


@dataclass
class _Instance:
    """One ``CONTROL_POLICY`` binding of the plan, with the state the platform holds for it."""

    instance_id: str
    binding: PluginBinding
    manifest: PluginManifest
    stage: str
    targets: tuple[str, ...]
    executor: _Executor
    execution_mode: ControlExecutionMode
    states: dict[str, Any] = field(default_factory=dict)
    batches: int = 0


class TickBatchedControlBridge(ControlStepHook):
    """The ``ControlStepHook`` that runs a plan's ``Control Policy Plugin`` instances.

    Pass the plan, the plugin manifests it was compiled with (the bridge checks each against the
    digest the plan locked), and the plugin implementations ``plugins`` keyed by
    ``(plugin_id, plugin_version)`` — an instance, a class or a zero-argument factory. An
    ``in_process`` plugin needs its implementation; an isolated plugin needs it only if its own
    ``fallback_batch`` should also be available when its worker is lost; a ``shared_gpu_pool``
    plugin is served by ``gpu_pool``.

    After a run, ``blackboard`` holds the final ``Control Blackboard``, ``fallbacks`` the
    diagnosis of every fallback and ``decision_times`` every instant the engine was paused.
    """

    def __init__(
        self,
        plan: BuildPlan,
        manifests: Mapping[tuple[str, str], PluginManifest],
        *,
        plugins: Mapping[tuple[str, str], Any] = {},
        gpu_pool: GpuInferencePool | None = None,
        event_detectors: Mapping[str, WindowedEventDetector] | None = None,
        worker_startup_timeout_s: float = DEFAULT_WORKER_STARTUP_TIMEOUT_S,
        run_id: str | None = None,
    ) -> None:
        self._plan = plan
        self._base_seed = plan.expanded_scenario.base_seed
        self._run_id = run_id or f"plan-{plan.build_plan_digest[:32]}"
        self._closed = False
        self._knobs: dict[str, ControlKnobSpec] | None = None
        self._entries: list[ControlReplayEntry] = []
        self._fallbacks: list[ControlFallback] = []
        self._instants: list[float] = []
        self._detectors: dict[str, WindowedEventDetector] = {
            **WINDOWED_EVENTS,
            **(event_detectors or {}),
        }
        self.blackboard = ScopedControlBlackboard.for_plan(plan)
        self._hosts: dict[tuple[str, str], _WorkerHost] = {}
        self._instances: list[_Instance] = []
        self._gpu_pool = gpu_pool
        self._model_policies: dict[tuple[str, str], ControlPolicyPlugin] = {}
        self._handed_device: ComputeDevice | None = None
        self._cpu: ComputeDevice | None = None
        try:
            self._bind(manifests, plugins, gpu_pool, worker_startup_timeout_s)
        except BaseException:
            self._close_workers()
            raise
        self._calendar = ControlCalendar.for_plan(plan)

    def _hand_model_device(
        self, policy: ControlPolicyPlugin | None, key: tuple[str, str], *, computes_batches: bool
    ) -> None:
        """Hand ``policy`` a device when it computes with a model, and remember it.

        The pool does the same for the instances it builds itself; this is for the copy the bridge
        builds from the plan's implementations. ``computes_batches`` says whether that copy is the
        policy that decides — it is under ``in_process`` isolation — in which case it is handed the
        device the host has. A copy kept only to answer the fallbacks of a pooled or isolated
        policy is handed the CPU (:func:`wsim.gpu_pool.cpu_compute_device`): it never computes a
        batch, so none of its weights is to sit on the device outside the pool's slots.
        """
        from wsim.gpu_pool.model_policy import computes_with_model, hand_device

        if policy is None or not computes_with_model(policy):
            return
        hand_device(policy, self._model_device() if computes_batches else self._cpu_device())
        self._model_policies[key] = policy

    def _model_device(self) -> ComputeDevice:
        """The device a model policy of this bridge is handed.

        It is the device of the pool when the pool says what it serves on — so that a policy
        computes where the pool computes — and otherwise the host's. It is found when a model
        policy is first met, so that a plan without one never asks PyTorch anything.
        """
        if self._handed_device is None:
            from wsim.gpu_pool.device import ComputeDevice, model_compute_device

            pool_device = getattr(self._gpu_pool, "device", None)
            self._handed_device = model_compute_device(
                pool_device if isinstance(pool_device, ComputeDevice) else None
            )
        return self._handed_device

    def _cpu_device(self) -> ComputeDevice:
        """The CPU of this host: the device of :meth:`_model_device` with the device left out."""
        if self._cpu is None:
            from wsim.gpu_pool.device import cpu_compute_device

            self._cpu = cpu_compute_device(self._model_device())
        return self._cpu

    # -- construction ------------------------------------------------------------

    def _bind(
        self,
        manifests: Mapping[tuple[str, str], PluginManifest],
        plugins: Mapping[tuple[str, str], Any],
        gpu_pool: GpuInferencePool | None,
        worker_startup_timeout_s: float,
    ) -> None:
        if not any(slot.instance_ids for slot in self._plan.control_dag):
            raise SemanticValidationError(
                "BuildPlan schedules no CONTROL_POLICY instance, so there is nothing for a control"
                " bridge to run",
                details={
                    "reason": "no_control_instances",
                    "build_plan_digest": self._plan.build_plan_digest,
                },
            )
        locked = {(item.plugin_id, item.version): item for item in self._plan.resolved_plugins}
        bindings = self._plan.expanded_scenario.plugin_bindings
        for slot in self._plan.control_dag:
            for instance_id in slot.instance_ids:
                binding = bindings[instance_id]
                manifest = self._locked_manifest(instance_id, binding, manifests, locked)
                key = (manifest.plugin_id, manifest.version)
                mode = manifest.execution_mode or ControlExecutionMode.CENTRALIZED
                if (
                    binding.trigger is not None
                    and binding.trigger.kind is TriggerKind.WINDOWED_EVENT
                ):
                    event_kind = binding.trigger.event_kind or ""
                    if event_kind not in self._detectors:
                        raise SemanticValidationError(
                            f"control policy binding '{instance_id}' uses windowed event"
                            f" '{event_kind}', which the bridge cannot evaluate; it knows"
                            f" {sorted(self._detectors)} — register a detector through"
                            " event_detectors for anything else",
                            details={"instance_id": instance_id, "event_kind": event_kind},
                        )
                executor = self._executor_for(
                    instance_id, manifest, plugins.get(key), gpu_pool, worker_startup_timeout_s
                )
                self._instances.append(
                    _Instance(
                        instance_id=instance_id,
                        binding=binding,
                        manifest=manifest,
                        stage=slot.stage_name,
                        targets=tuple(sorted(_scope_targets(binding, self._plan))),
                        executor=executor,
                        execution_mode=mode,
                    )
                )

    def _locked_manifest(
        self,
        instance_id: str,
        binding: PluginBinding,
        manifests: Mapping[tuple[str, str], PluginManifest],
        locked: Mapping[tuple[str, str], Any],
    ) -> PluginManifest:
        """The manifest of ``binding`` — present, a control policy, and the one the plan locked."""
        key = (binding.plugin_id, binding.plugin_version)
        manifest = manifests.get(key)
        if manifest is None:
            raise ResourceNotFoundError(
                f"control policy binding '{instance_id}' resolves plugin '{key[0]}@{key[1]}', but"
                " no manifest of it was supplied to the control bridge",
                details={"instance_id": instance_id, "plugin_id": key[0], "plugin_version": key[1]},
            )
        if manifest.kind is not PluginKind.CONTROL_POLICY:
            raise SemanticValidationError(
                f"control policy binding '{instance_id}' resolves plugin '{key[0]}@{key[1]}', which"
                f" is a {manifest.kind.value} plugin",
                details={"instance_id": instance_id, "kind": manifest.kind.value},
            )
        lock = locked.get(key)
        if lock is not None and lock.manifest_sha256 != sha256_canonical(manifest):
            raise ArtifactIntegrityError(
                f"the manifest of plugin '{key[0]}@{key[1]}' supplied for control policy binding"
                f" '{instance_id}' is not the one the BuildPlan locked",
                details={
                    "reason": "locked_manifest_mismatch",
                    "instance_id": instance_id,
                    "plugin_id": key[0],
                    "plugin_version": key[1],
                    "locked_manifest_sha256": lock.manifest_sha256,
                    "supplied_manifest_sha256": sha256_canonical(manifest),
                },
            )
        return manifest

    def _executor_for(
        self,
        instance_id: str,
        manifest: PluginManifest,
        source: Any,
        gpu_pool: GpuInferencePool | None,
        worker_startup_timeout_s: float,
    ) -> _Executor:
        key = (manifest.plugin_id, manifest.version)
        what = f"plugin '{key[0]}@{key[1]}' of control policy binding '{instance_id}'"
        fallback_plugin = None
        if source is not None:
            fallback_plugin = instantiate(source, what=what)
        # The copy built here decides only under in_process isolation. Under the other two the
        # batches are computed elsewhere — by the pool's own instance, by the worker process — and
        # this copy answers the fallbacks alone.
        self._hand_model_device(
            fallback_plugin, key, computes_batches=manifest.isolation not in _DECIDED_ELSEWHERE
        )
        if manifest.isolation is ExecutionIsolation.SUBPROCESS_IPC:
            host = self._hosts.get(key)
            if host is None:
                worker = SubprocessPluginWorker(
                    manifest.entrypoint, startup_timeout_s=worker_startup_timeout_s
                )
                host = _WorkerHost(worker)
                self._hosts[key] = host
                try:
                    worker.start()
                except PluginWorkerError as error:
                    host.broken = error.message
                    if error.details.get("reason") == "load_failed":
                        raise ResourceNotFoundError(
                            error.message,
                            details={
                                "reason": "entrypoint_not_loadable",
                                "instance_id": instance_id,
                                "plugin_id": key[0],
                                "plugin_version": key[1],
                                "entrypoint": manifest.entrypoint,
                            },
                        ) from error
                    raise
            return _SubprocessExecutor(host, fallback_plugin)
        if manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL:
            if gpu_pool is None:
                raise SemanticValidationError(
                    f"{what} runs in shared_gpu_pool isolation, which needs a GpuInferencePool:"
                    " pass gpu_pool= to TickBatchedControlBridge",
                    details={"instance_id": instance_id, "plugin_id": key[0]},
                )
            return _PooledExecutor(gpu_pool, fallback_plugin)
        if fallback_plugin is None:
            raise ResourceNotFoundError(
                f"{what} runs in_process but no implementation of it was supplied in plugins",
                details={
                    "reason": "missing_plugin_implementation",
                    "instance_id": instance_id,
                    "plugin_id": key[0],
                    "plugin_version": key[1],
                },
            )
        return _InProcessExecutor(fallback_plugin)

    # -- observability ----------------------------------------------------------

    @property
    def plan(self) -> BuildPlan:
        return self._plan

    @property
    def run_id(self) -> str:
        """The ``run_id`` every ``TickBatchRequest`` of this bridge carries."""
        return self._run_id

    @property
    def instances(self) -> tuple[str, ...]:
        """The control instances in the order the plan's stage DAG runs them."""
        return tuple(item.instance_id for item in self._instances)

    @property
    def decision_times(self) -> tuple[float, ...]:
        """Every virtual instant at which the bridge had the runner pause the engine."""
        return tuple(self._instants)

    @property
    def fallbacks(self) -> tuple[ControlFallback, ...]:
        """Diagnosis of every batch that was answered by a fallback action, in decision order."""
        return tuple(self._fallbacks)

    def policy_models(self) -> dict[str, PolicyModelRecord]:
        """What each ``Control Policy Plugin`` of this plan that computes with a model was handed,
        as the ``RunManifest`` records it: ``"plugin_id@version"`` -> the device, and the digest of
        the weights when the policy declares one.

        A policy the pool serves is reported as the pool handed it. One that runs in process, or
        in a worker process, is reported on the device of this host. A pool that does not say what
        it handed — the gateway wraps each job's pool in one that forwards only the serving calls —
        leaves a pooled policy to be reported on the device of this host too, which is the device
        the gateway builds its pools on. A plan that schedules no such policy gives an empty
        mapping.
        """
        from wsim.gpu_pool.model_policy import ModelPolicyBinding, model_sha256_of

        bound_by_pool = getattr(self._gpu_pool, "model_policies", None)
        pooled = bound_by_pool() if callable(bound_by_pool) else {}
        records: dict[str, PolicyModelRecord] = {}
        for instance in self._instances:
            key = (instance.manifest.plugin_id, instance.manifest.version)
            name = f"{key[0]}@{key[1]}"
            if name in records:
                continue
            handed = pooled.get(key)
            if handed is None:
                built_here = self._model_policies.get(key)
                if built_here is None:
                    continue
                handed = ModelPolicyBinding(self._model_device(), model_sha256_of(built_here))
            records[name] = PolicyModelRecord(
                device=handed.device.device,
                backend=handed.device.backend,
                model_sha256=handed.model_sha256,
            )
        return records

    @property
    def worker_starts(self) -> dict[str, int]:
        """``"plugin_id@version" ->`` how many worker processes were started for that plugin."""
        return {f"{key[0]}@{key[1]}": host.worker.starts for key, host in self._hosts.items()}

    @property
    def worker_pids(self) -> dict[str, int | None]:
        """``"plugin_id@version" -> pid`` of every isolated plugin worker currently running."""
        return {f"{key[0]}@{key[1]}": host.worker.pid for key, host in self._hosts.items()}

    # -- ControlStepHook --------------------------------------------------------

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
        self._require_open()
        return self._calendar.next_instant(after_s, started=bool(self._instants))

    def execute_decision_point(
        self, sim_time_s: float, engine: SimulationEngineAdapter
    ) -> list[ScheduledKnobCommit]:
        self._require_open()
        self._knobs = {knob.knob_id: knob for knob in engine.capability_manifest().knobs}
        due = self._calendar.due(sim_time_s)
        views: dict[tuple[str, ...], dict[str, SimViewSnapshot]] = {}

        def targets_of(instance: _Instance) -> dict[str, SimViewSnapshot]:
            if instance.targets not in views:
                views[instance.targets] = engine.snapshot_views(instance.targets)
            return views[instance.targets]

        commits: list[ScheduledKnobCommit] = []
        for instance in self._instances:
            if instance.instance_id not in due:
                continue
            snapshots = targets_of(instance)
            if not self._event_holds(instance, snapshots):
                continue
            self._calendar.mark_fired(instance.instance_id, sim_time_s)
            request = self._request(instance, sim_time_s, snapshots)
            decision = self._decide(instance, request)
            logged, instance_commits, writes = self._apply(instance, request, decision)
            commits.extend(instance_commits)
            self._entries.append(
                ControlReplayEntry(
                    sim_time_s=sim_time_s,
                    stage_name=instance.stage,
                    instance_id=instance.instance_id,
                    target_ids=instance.targets,
                    actions=logged,
                    blackboard_writes=writes,
                    fallback_triggered=decision.fallback is not None,
                    fallback_reason=FALLBACK_REASON if decision.fallback is not None else "",
                )
            )
        self._instants.append(sim_time_s)
        return commits

    def replay_entries(self) -> list[ControlReplayEntry]:
        return list(self._entries)

    def close(self) -> None:
        self._closed = True
        self._close_workers()

    # -- one decision instant ---------------------------------------------------

    def _require_open(self) -> None:
        if self._closed:
            raise WsimError(
                "this TickBatchedControlBridge was closed; create a new one for the next run",
                details={"reason": "bridge_closed"},
            )

    def _event_holds(self, instance: _Instance, snapshots: Mapping[str, SimViewSnapshot]) -> bool:
        """Whether the instance's trigger fires now. Only a windowed event depends on state."""
        trigger = instance.binding.trigger
        if trigger is None or trigger.kind is not TriggerKind.WINDOWED_EVENT:
            return True
        detector = self._detectors[trigger.event_kind or ""]
        return bool(detector(snapshots, instance.binding.params))

    def _request(
        self, instance: _Instance, sim_time_s: float, snapshots: Mapping[str, SimViewSnapshot]
    ) -> TickBatchRequest:
        """Aggregate every target of the instance into the single batch of this instant."""
        keys = (
            instance.targets
            if instance.execution_mode is ControlExecutionMode.PER_TARGET
            else (CENTRALIZED_STATE_KEY,)
        )
        request = TickBatchRequest(
            request_id=f"{instance.instance_id}:{sim_time_s:.9f}:{instance.batches}",
            run_id=self._run_id,
            instance_id=instance.instance_id,
            plugin_id=instance.manifest.plugin_id,
            plugin_version=instance.manifest.version,
            stage_name=instance.stage,
            execution_mode=instance.execution_mode,
            sim_time_s=sim_time_s,
            target_views=dict(sorted(snapshots.items())),
            target_states={key: copy.deepcopy(instance.states.get(key, {})) for key in keys},
            blackboard_snapshot=self.blackboard.snapshot(),
            target_rng_seeds={
                key: sub_stream_seed(self._base_seed, instance.instance_id, key, instance.batches)
                for key in keys
            },
            params=copy.deepcopy(instance.binding.params),
            timeout_ms=instance.manifest.timeout_ms,
        )
        instance.batches += 1
        return request

    def _decide(self, instance: _Instance, request: TickBatchRequest) -> _Decision:
        """Run the batch, or take a fallback action when the plugin cannot answer."""
        timeout_s = instance.manifest.timeout_ms / 1000.0
        try:
            response = instance.executor.run(request, timeout_s)
        except _BatchFailure as failure:
            actions = failure.actions
            if actions is None:
                actions = instance.executor.fallback(request, timeout_s)
            held = actions is None
            self._fallbacks.append(
                ControlFallback(
                    sim_time_s=request.sim_time_s,
                    instance_id=instance.instance_id,
                    kind=failure.kind,
                    detail=failure.detail,
                    held=held,
                    action_count=len(actions or {}),
                )
            )
            _logger.warning(
                "control fallback at t=%s s for '%s' (%s): %s",
                request.sim_time_s,
                instance.instance_id,
                failure.kind.value,
                failure.detail,
            )
            return _Decision(dict(actions or {}), {}, {}, failure.kind)
        return _Decision(
            dict(response.actions_by_target),
            dict(response.updated_states_by_target),
            dict(response.blackboard_writes),
            None,
        )

    def _apply(
        self, instance: _Instance, request: TickBatchRequest, decision: _Decision
    ) -> tuple[tuple[ControlAction, ...], list[ScheduledKnobCommit], dict[str, Any]]:
        """Guard every write of a decision against the plan, then make it take effect."""
        allowed = set(state_keys_of(request))
        for key in decision.states:
            if key not in allowed:
                raise SchemaValidationError(
                    f"control policy binding '{instance.instance_id}' returned state for '{key}',"
                    " which is outside its batch: state is kept per target in per_target mode"
                    f" (and under '{CENTRALIZED_STATE_KEY}' only, in centralized mode)",
                    details={"instance_id": instance.instance_id, "state_key": key},
                )
        writes = self._guard_blackboard(instance, decision.blackboard_writes)
        self.blackboard.commit(instance.instance_id, writes)
        instance.states.update(decision.states)
        commits = self._commits(instance, request.sim_time_s, decision.actions)
        logged = tuple(decision.actions[target_id] for target_id in sorted(decision.actions))
        return logged, commits, writes

    def _guard_blackboard(self, instance: _Instance, writes: Mapping[str, Any]) -> dict[str, Any]:
        """Check a plugin's ``blackboard_writes`` topic by topic against the plan's owners."""
        guarded: dict[str, Any] = {}
        for target_id, topics in _as_mapping(
            writes, what=f"blackboard_writes of '{instance.instance_id}'"
        ).items():
            topics = _as_mapping(
                topics, what=f"blackboard_writes['{target_id}'] of '{instance.instance_id}'"
            )
            for topic, value in topics.items():
                self.blackboard.require_writer(instance.instance_id, str(target_id), str(topic))
                guarded.setdefault(str(target_id), {})[str(topic)] = jsonable(
                    value, what=f"Control Blackboard value of '{topic}' on '{target_id}'"
                )
        return guarded

    def _require_knob_owner(self, instance: _Instance, target_id: str, knob_id: str) -> None:
        owner = self._plan.scoped_knob_owners.get(knob_owner_key(target_id, knob_id))
        if owner == instance.instance_id:
            return
        raise SingleWriterConflictError(
            f"control policy binding '{instance.instance_id}' cannot write Control Knob"
            f" '{knob_id}' on target '{target_id}': "
            + (
                f"it is written by '{owner}'"
                if owner is not None
                else "no control policy binding owns it on that target"
            ),
            details={
                "owner": owner,
                "claimant": instance.instance_id,
                "knob_id": knob_id,
                "target_id": target_id,
            },
        )

    def _commits(
        self, instance: _Instance, sim_time_s: float, actions: Mapping[str, ControlAction]
    ) -> list[ScheduledKnobCommit]:
        """Turn authorized knob writes into ``Δt``-delayed commits that honour the knob spec."""
        assert self._knobs is not None
        apply_at = commit_apply_time(sim_time_s, instance.manifest.decision_delay_s)
        commits: list[ScheduledKnobCommit] = []
        for target_id in sorted(actions):
            knob_writes = actions[target_id].knob_writes
            for knob_id in knob_writes:
                self._require_knob_owner(instance, target_id, knob_id)
            for knob_id in sorted(knob_writes):
                spec = self._knobs.get(knob_id)
                if spec is None:
                    raise CapabilityMismatchError(
                        f"control policy binding '{instance.instance_id}' wrote Control Knob"
                        f" '{knob_id}', which this engine's capability manifest does not declare",
                        details={
                            "instance_id": instance.instance_id,
                            "knob_id": knob_id,
                            "known_knobs": sorted(self._knobs),
                        },
                    )
                value = knob_writes[knob_id]
                validate_against_schema(
                    value,
                    spec.value_json_schema,
                    subject=(
                        f"value control policy binding '{instance.instance_id}' wrote to Control"
                        f" Knob '{knob_id}' on target '{target_id}'"
                    ),
                    context={"instance_id": instance.instance_id, "target_id": target_id},
                )
                commits.append(
                    ScheduledKnobCommit(
                        apply_at_s=apply_at,
                        target_id=target_id,
                        knob_id=knob_id,
                        value=value,
                        apply_boundary=spec.apply_boundary,
                        dirty_graphs=spec.dirty_graphs,
                        source_instance_id=instance.instance_id,
                    )
                )
        return commits

    def _close_workers(self) -> None:
        for host in self._hosts.values():
            host.close()


@dataclass(frozen=True)
class _Decision:
    """What one batch produced: actions, updated state, blackboard writes, and a fallback kind."""

    actions: dict[str, ControlAction]
    states: dict[str, Any]
    blackboard_writes: Mapping[str, Any]
    fallback: FallbackKind | None


def _scope_targets(binding: PluginBinding, plan: BuildPlan) -> list[str]:
    """Canonical targets of a binding's ``Control Scope`` — those the plan arbitrated it for.

    The scope is re-expanded against the plan's own expanded scenario, which is deterministic and
    yields exactly the closure the compiler used to record ownership.
    """
    from wsim.compiler import expand_control_scope

    return list(expand_control_scope(binding.scope, plan.expanded_scenario))


def scope_targets_of(plan: BuildPlan, instance_id: str) -> tuple[str, ...]:
    """The canonical targets a control instance of ``plan`` aggregates into each of its batches."""
    binding = plan.expanded_scenario.plugin_bindings[instance_id]
    return tuple(sorted(_scope_targets(binding, plan)))


if (
    __name__ == "__main__"
):  # ``python -m wsim.runtime.control_bridge --entrypoint <module:attribute>``
    raise SystemExit(worker_main())
