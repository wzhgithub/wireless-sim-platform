"""Simulation Runner (Seam S2): ``run_simulation`` and its supporting public seams.

Public seams
------------
* :func:`run_simulation` — ``BuildPlan`` + ``SimulationEngineAdapter`` + ``ArtifactStore`` →
  ``RunManifest`` (conforms to ``RunSimulator``).
* :class:`SimulationRunner` — the object behind it: one run per instance, with the lifecycle
  state machine, a wall-clock timeout and cooperative cancellation.
* :class:`RunnerLifecycle` — the runner state machine itself: every move is checked against
  the transition graph ``CREATED → … → SUCCEEDED`` and its explicit failure states.
* :class:`PacketLineageTracker` — assigns ``PacketLineage`` across hops and ARQ attempts and
  counts end-to-end deliveries exactly once per flow packet.
* :func:`write_packet_trace_parquet` / :func:`read_packet_trace_parquet` — the canonical
  Parquet packet trace.
* :func:`write_event_trace_parquet` / :func:`read_event_trace_parquet` — the canonical Parquet
  engine event trace.
* :func:`write_control_replay_parquet` / :func:`read_control_replay_parquet` — the
  canonical Parquet log of the control decisions of a run.
* :func:`delivery_curve` / :func:`write_delivery_curve_parquet` /
  :func:`read_delivery_curve_parquet` — what became of a run's traffic, second by second,
  archived beside the traces of a run over a ``Constellation``.

Control and reproduction
------------------------
* :class:`TickBatchedControlBridge` — the ``ControlStepHook`` that runs a plan's
  ``Control Policy Plugin`` instances tick by tick: one batched call per ``(sim_time_s, stage)``
  in ``in_process``, ``subprocess_ipc`` or ``shared_gpu_pool`` isolation.
* :class:`SubprocessPluginWorker` — a real plugin worker process behind a JSON-line pipe protocol.
* :class:`ScopedControlBlackboard` — the single-writer ``Control Blackboard`` of a run.
* :func:`reproduce_run` / :class:`ActionLogReplayHook` — dual-track reproduction
  (``LIVE_REEXEC`` and ``ACTION_LOG_REPLAY``) from a parent run's archived decisions.
* :class:`ControlCalendar` — the trigger grids of a plan's control bindings.
* :func:`invoke_tick_batch` — the one mapping of a ``TickBatchRequest`` onto the plugin contract.
"""

from wsim.runtime.blackboard import FrozenBlackboard, ScopedControlBlackboard
from wsim.runtime.control_bridge import (
    CENTRALIZED_STATE_KEY,
    FALLBACK_REASON,
    ControlCalendar,
    ControlFallback,
    FallbackKind,
    PluginWorkerError,
    SubprocessPluginWorker,
    TickBatchedControlBridge,
    WindowedEventDetector,
    invoke_tick_batch,
    load_entrypoint,
)
from wsim.runtime.delivery_curve import (
    DELIVERY_CURVE_CATEGORY,
    DeliverySecond,
    delivery_curve,
    delivery_curve_csv,
    delivery_curve_markdown,
    delivery_curve_uri,
    read_delivery_curve_parquet,
    write_delivery_curve_parquet,
)
from wsim.runtime.lineage import PacketLineageTracker
from wsim.runtime.replay import ActionLogReplayHook, locked_manifests, reproduce_run
from wsim.runtime.runner import RunnerLifecycle, SimulationRunner, run_simulation
from wsim.runtime.trace import (
    TraceEvent,
    packet_trace_uri,
    read_control_replay_parquet,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
    write_control_replay_parquet,
    write_event_trace_parquet,
    write_packet_trace_parquet,
)

__all__ = [
    "ActionLogReplayHook",
    "CENTRALIZED_STATE_KEY",
    "FALLBACK_REASON",
    "ControlCalendar",
    "ControlFallback",
    "FallbackKind",
    "PluginWorkerError",
    "FrozenBlackboard",
    "PacketLineageTracker",
    "RunnerLifecycle",
    "ScopedControlBlackboard",
    "SimulationRunner",
    "SubprocessPluginWorker",
    "TickBatchedControlBridge",
    "WindowedEventDetector",
    "invoke_tick_batch",
    "load_entrypoint",
    "locked_manifests",
    "reproduce_run",
    "TraceEvent",
    "packet_trace_uri",
    "read_control_replay_parquet",
    "read_event_trace_parquet",
    "read_packet_trace_parquet",
    "run_simulation",
    "trace_uri",
    "write_control_replay_parquet",
    "write_event_trace_parquet",
    "write_packet_trace_parquet",
    "DELIVERY_CURVE_CATEGORY",
    "DeliverySecond",
    "delivery_curve",
    "delivery_curve_csv",
    "delivery_curve_markdown",
    "delivery_curve_uri",
    "read_delivery_curve_parquet",
    "write_delivery_curve_parquet",
]
