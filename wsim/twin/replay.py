"""Playback of a run window by window: what the three tiers of the playback read.

A finished run is a packet trace, an engine event trace and a control log. A page of the console
cannot hold a million packet records, and does not need them: it shows one statistics window at a
time. :func:`aggregate_run` folds a run's traces into windows of ``window_ms`` milliseconds (100 by
default), once, and keeps the result as arrays — one row per window, one column per node. What the
console reads is made from those arrays only when it is asked for, in three tiers:

1. :meth:`TwinReplayService.get_playback_meta` — the shape of the run and its static cast, before
   the first frame is asked for: how long it runs, how many windows it has, its nodes, the moments
   its timeline marks, and the ``ConfidenceLevel`` of it all.
2. :meth:`TwinReplayService.get_playback_frames` — one page of windows, each with the network's
   totals, every base station and every terminal as the window saw them.
3. :meth:`TwinReplayService.get_playback_detail` — one node in one window: the ``Physical Resource
   Block`` s it was given, slot by slot, and its packets one by one.

Nothing here computes a simulation. Every number is read off what the engine traced, and a
quantity the engine did not trace is absent — ``None`` — and never made up. A run that kept no
``Physical Resource Block`` allocations, as one made on the containerized engine may not, answers
the third tier with an empty list.

Beside the windows, a folded run says of each ``Base Station`` over the whole run what it was
granted and what it carried (:meth:`AggregatedRun.resources`): the blocks its scheduler granted,
the blocks it had, the ``Resource Utilisation`` of the one over the other — the same share each
window's ``prb_utilization`` is, over a longer time — and its ``Carrying Efficiency``, a payload
divided by the blocks it was granted. The payload is what was delivered on the station's grants: a
station that grants the uplink (:class:`StationResources` says which) is measured by what its
terminals sent it and it handed on, and by what it sent its terminals; any other station, by what
it sent that arrived, as it always was. A station that granted no blocks, as one whose access is
not scheduled in blocks does not, has no carrying efficiency: there is nothing to divide by.

The aggregated windows of a run are kept in memory by :class:`AggregationCache`, under the run and
the window length, and never past a bound. Two runs share nothing there, and a cache that is
cleared holds nothing.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt
import pyarrow.parquet as pq
from pydantic import Field

from wsim.contracts import (
    BuildPlan,
    ControlReplayEntry,
    FailureReasonCode,
    PacketEventRecord,
    RunManifest,
    ScenarioSpec,
    SimulationMetricsSummary,
)
from wsim.contracts.enums import (
    ConfidenceLevel,
    EngineBackendKind,
    LinkRole,
    MaterializedIrKind,
    NodeRole,
)
from wsim.contracts.errors import SchemaValidationError
from wsim.contracts.protocols import ArtifactStore
from wsim.contracts.twin import (
    HandoverEventRecord,
    PlaybackDetailResponse,
    PlaybackEventMarker,
    PlaybackFrame,
    PlaybackFramesPage,
    PlaybackMeta,
    PlaybackNodeInfo,
    PrbAllocationEntry,
    Ratio,
    StationWindowSample,
    TerminalWindowSample,
    TwinFrozenModel,
)
from wsim.engine_ref.primitives import build_mobility
from wsim.runtime.trace import (
    CONTROL_LOG_CATEGORY,
    EVENT_TRACE_CATEGORY,
    PACKET_TRACE_CATEGORY,
    TraceEvent,
    read_control_replay_parquet,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
)

__all__ = [
    "DEFAULT_WINDOW_MS",
    "MAX_REPLAY_CELLS",
    "MAX_WINDOW_MS",
    "AggregatedRun",
    "AggregationCache",
    "RunDirectory",
    "RunResourcesResponse",
    "StationResources",
    "StationResourcesResponse",
    "TwinReplayService",
    "aggregate_run",
    "read_run_traces",
]

#: Length of the statistics windows a run is folded into unless a session asks for another.
DEFAULT_WINDOW_MS = 100

#: The shortest statistics window a run is folded into, in milliseconds: one.
MIN_WINDOW_MS = 1

#: The longest statistics window a run is folded into, in milliseconds: one minute.
MAX_WINDOW_MS = 60_000

#: The most cells one aggregation of a run holds — its windows times its nodes. A window shorter
#: than a run needs would ask for more than the host could hold, and is refused before a single
#: array is made for it.
MAX_REPLAY_CELLS = 4_000_000

#: The ``event_kind`` of each engine event the playback reads.
_PRB_ALLOCATION_EVENT = "prb_allocation"
_HANDOVER_EVENT = "handover"
_MEASUREMENT_EVENT = "neighbor_measurement"
_NODE_ENABLED_EVENT = "node_enabled"
_NODE_STATE_EVENT = "node_state"
_JAMMER_STATE_EVENT = "jammer_state"

_PRB_ENTRY_FIELDS = ("slot_index", "node_id", "link_direction", "start_prb", "prb_count")
#: The MAC by which a node is measured: it schedules its own queue by ``mac.prb_ofdma.v1``, and
#: grants the uplinks of its terminals by ``mac.ul_grant.v1``.
_SCHEDULING_MACS = frozenset({"mac.prb_ofdma.v1", "mac.ul_grant.v1"})
#: The MAC by which a ``Base Station`` grants the uplink of its terminals. Both kinds of its
#: grants are paid for from the station's blocks, so the hops of both directions are its payload.
_UPLINK_GRANT_MAC = "mac.ul_grant.v1"
_NODE_PREFIX = "node:"

#: File-level metadata key under which ``plugins_examples.geometry_propagation`` writes what each
#: blocked path met.
_OCCLUSIONS_METADATA_KEY = b"wsim.geometry_occlusions"

#: Roles through which a ``Terminal Node`` accesses the network: what the playback calls a
#: ``Base Station``.
_STATION_ROLES = frozenset({NodeRole.GATEWAY, NodeRole.RELAY})

Array = npt.NDArray[np.float64]


class RunSource(Protocol):
    """What the playback reads of a store: a stored plan, and a file verified against its digest."""

    def get_build_plan(self, build_plan_digest: str) -> BuildPlan: ...

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path: ...


class RunDirectory:
    """A store's directory as a :class:`RunSource`, for an analyzer given the directory alone.

    An ``AnalyzerPlugin`` is handed the directory of a run's files and nothing else. The run's
    ``BuildPlan`` is in the authoritative database in that directory, so it is read from there —
    read only, through the frozen ``build_plans`` table — and a file is found by its address.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def get_build_plan(self, build_plan_digest: str) -> BuildPlan:
        database = self._directory / "authority.sqlite3"
        if not database.is_file():
            raise LookupError(f"no authoritative store stands in {str(self._directory)!r}")
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "SELECT plan_json FROM build_plans WHERE build_plan_digest=?",
                (build_plan_digest,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise LookupError("the build plan of the run is not in this store")
        return BuildPlan.model_validate_json(row[0])

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path:
        from wsim.store.artifacts import sha256_of_file

        path = self._directory / uri
        if not path.is_file() or sha256_of_file(path) != expected_sha256:
            raise LookupError(f"no file at {uri!r} hashes to the digest the run recorded")
        return path


# ---------------------------------------------------------------------------
# What a run traced
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OcclusionSample:
    """One moment at which a body of the venue stood on a path between two nodes."""

    sim_time_s: float
    src_node_id: str
    dst_node_id: str
    occluding_obstacle_ids: tuple[str, ...]


@dataclass(frozen=True)
class RunTraces:
    """Everything a finished run traced, read once."""

    manifest: RunManifest
    records: tuple[PacketEventRecord, ...] = ()
    events: tuple[TraceEvent, ...] = ()
    replay: tuple[ControlReplayEntry, ...] = ()
    scenario: ScenarioSpec | None = None
    """The run's scenario, when its ``BuildPlan`` could be read; ``None`` when it could not."""
    occlusions: tuple[OcclusionSample, ...] = ()
    prb_blocks: Mapping[str, int] = field(default_factory=dict)
    """``Physical Resource Block`` s in a slot, by the node whose interface schedules them."""
    prb_slot_s: Mapping[str, float] = field(default_factory=dict)
    """Length of a slot of each such interface, in seconds."""
    uplink_granting: frozenset[str] = frozenset()
    """The nodes one of whose Radio Interfaces mounts ``mac.ul_grant.v1``."""


def read_run_traces(manifest: RunManifest, source: ArtifactStore | RunSource | Path) -> RunTraces:
    """Read what the run ``manifest`` archived, checking each file against its recorded checksum.

    ``source`` is the store, or the directory of one (:class:`RunDirectory`). A run that archived
    no event trace or no control log has none here, and the playback reads what there is.
    """
    if isinstance(source, Path):
        source = RunDirectory(source)
    checksums = manifest.artifact_checksums

    def read(category: str, reader: Any) -> tuple[Any, ...]:
        if category not in checksums:
            return ()
        sha256 = checksums[category]
        return tuple(reader(source.verify_file_sha256(trace_uri(category, sha256), sha256)))

    records = read(PACKET_TRACE_CATEGORY, read_packet_trace_parquet)
    events = read(EVENT_TRACE_CATEGORY, read_event_trace_parquet)
    replay = read(CONTROL_LOG_CATEGORY, read_control_replay_parquet)
    scenario: ScenarioSpec | None = None
    occlusions: list[OcclusionSample] = []
    prb_blocks: dict[str, int] = {}
    prb_slot_s: dict[str, float] = {}
    uplink_granting: frozenset[str] = frozenset()
    try:
        plan = source.get_build_plan(manifest.build_plan_digest)
    except LookupError:
        plan = None
    if plan is not None:
        scenario = plan.expanded_scenario
        prb_blocks, prb_slot_s = _prb_interfaces(scenario)
        uplink_granting = _uplink_granting(scenario)
        for artifact in plan.materialized_irs:
            if artifact.kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR:
                occlusions.extend(
                    _occlusions_of(
                        source.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
                    )
                )
    return RunTraces(
        manifest=manifest,
        records=records,
        events=events,
        replay=replay,
        scenario=scenario,
        occlusions=tuple(occlusions),
        prb_blocks=prb_blocks,
        prb_slot_s=prb_slot_s,
        uplink_granting=uplink_granting,
    )


def _prb_interfaces(scenario: ScenarioSpec) -> tuple[dict[str, int], dict[str, float]]:
    """The ``Physical Resource Block`` s of a slot, and the length of a slot, by the node that
    schedules them. Only a node with ``mac.prb_ofdma.v1`` or ``mac.ul_grant.v1`` on an interface
    has either."""
    blocks: dict[str, int] = {}
    slots: dict[str, float] = {}
    for node_id, node in scenario.nodes.items():
        profile = scenario.node_profiles.get(node.profile_id)
        if profile is None:
            continue
        for interface in profile.interfaces:
            if interface.protocol_stack.type in _SCHEDULING_MACS:
                params = interface.protocol_stack.params
                blocks[node_id] = int(params.get("total_prbs", 0))
                slots[node_id] = float(params.get("slot_duration_s", 0.001))
    return blocks, slots


def _uplink_granting(scenario: ScenarioSpec) -> frozenset[str]:
    """The nodes one of whose Radio Interfaces mounts ``mac.ul_grant.v1``: the stations whose
    blocks paid for the uplinks of their terminals as well as for their own packets."""
    return frozenset(
        node_id
        for node_id, node in scenario.nodes.items()
        for interface in (
            scenario.node_profiles[node.profile_id].interfaces
            if node.profile_id in scenario.node_profiles
            else ()
        )
        if interface.protocol_stack.type == _UPLINK_GRANT_MAC
    )


def _occlusions_of(channel_trace: Path) -> Iterator[OcclusionSample]:
    """The blocked samples a geometry materializer wrote beside a channel trace.

    Each is named ``src/src_interface>dst/dst_interface@time`` and says which bodies the path
    crossed. A trace written by a materializer that records nothing of the kind yields none.
    """
    raw = (pq.read_schema(channel_trace).metadata or {}).get(_OCCLUSIONS_METADATA_KEY)
    if not raw:
        return
    try:
        written = json.loads(raw.decode("utf-8"))
    except ValueError:
        return
    if not isinstance(written, Mapping):
        return
    for name, entry in written.items():
        if not isinstance(entry, Mapping) or not entry.get("occluding_obstacle_ids"):
            continue
        path, _, when = str(name).rpartition("@")
        source, _, rest = path.partition(">")
        try:
            sim_time_s = float(when)
        except ValueError:
            continue
        yield OcclusionSample(
            sim_time_s=sim_time_s,
            src_node_id=source.split("/", 1)[0],
            dst_node_id=rest.split("/", 1)[0],
            occluding_obstacle_ids=tuple(str(item) for item in entry["occluding_obstacle_ids"]),
        )


# ---------------------------------------------------------------------------
# The aggregation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StationResources:
    """What one ``Base Station`` was granted and carried over a whole run.

    ``prb_granted`` counts the ``Physical Resource Block`` s its scheduler granted and
    ``prb_available`` those of every slot of the run, so ``resource_utilisation`` is the share of
    its blocks that were granted, as each window's is of that window's; the mean of the windows is
    the run's own share only when the run is a whole number of windows of one length, since a run
    that ends inside a window leaves a shorter last one, measured against a whole window's blocks.

    ``payload_delivered_bytes`` is the payload delivered on those blocks, and which hops are the
    station's depends on how its access is scheduled:

    * A station that mounts ``mac.ul_grant.v1`` is granted blocks in both directions — for the
      packets of its own queue and for the uplinks of its terminals — so its payload is what was
      delivered between it and its terminals. What it sent a terminal is delivered when it
      arrives. What a terminal sent it is delivered when the station hands the packet on and that
      arrives, or when the station is where the packet was bound for. A packet a terminal sent
      that the station then lost on its way on, or still holds when the run ends, is not carried.
    * Any other station, as one mounting ``mac.prb_ofdma.v1`` alone, is granted blocks for its own
      packets only, so its payload is what it sent that arrived, whoever received it: what its
      terminals send it by a schedule of their own used none of its blocks.

    The ``Carrying Efficiency`` is that payload divided by the blocks the station was granted:
    ``None`` when it was granted none, since there is then nothing to divide by.
    """

    node_id: str
    prb_granted: int
    prb_available: float
    payload_delivered_bytes: int

    @property
    def resource_utilisation(self) -> float:
        return self.prb_granted / self.prb_available if self.prb_available else 0.0

    @property
    def carrying_efficiency_bytes_per_prb(self) -> float | None:
        if self.prb_granted <= 0:
            return None
        return self.payload_delivered_bytes / self.prb_granted


# ---------------------------------------------------------------------------
# What a run's stations were granted and carried, as the gateway answers it
# ---------------------------------------------------------------------------


class StationResourcesResponse(TwinFrozenModel):
    """What one ``Base Station`` of a run was granted and carried over the whole run.

    ``prb_granted`` counts the ``Physical Resource Block`` s its scheduler granted and
    ``prb_available`` those of every slot of the run. ``resource_utilisation`` is the share of the
    latter that were granted — the measure of the windowed playback, over the whole run — and
    ``carrying_efficiency_bytes_per_prb`` the payload delivered on its grants divided by their
    number of blocks: for a station that grants the uplink, what it sent its terminals and what its
    terminals sent it and it handed on; for any other station, what it sent that arrived. It is
    absent when it was granted none.
    """

    node_id: str = Field(min_length=1)
    prb_granted: int = Field(ge=0)
    prb_available: float = Field(ge=0.0)
    resource_utilisation: Ratio = 0.0
    payload_delivered_bytes: int = Field(ge=0)
    carrying_efficiency_bytes_per_prb: float | None = None
    """``None`` for a station that granted no blocks: there is nothing to divide its payload by."""


class RunResourcesResponse(TwinFrozenModel):
    """A run's stations' resources over the whole run, and how many ``Cell Handover`` it had."""

    run_id: str = Field(min_length=1)
    handover_count: int = Field(ge=0)
    stations: tuple[StationResourcesResponse, ...] = ()


def _blocks_available(run: AggregatedRun, node_id: str) -> float:
    """The blocks a station's scheduler had over the whole run: those of one slot, as many times as
    the run holds slots; ``0.0`` for a station that schedules no blocks."""
    blocks = run.traces_prb_blocks.get(node_id, 0)
    if not blocks:
        return 0.0
    slot_s = run.traces_prb_slot_s.get(node_id, 0.0)
    return blocks * math.floor(run.duration_s / slot_s + 1e-9) if slot_s > 0.0 else 0.0


@dataclass
class AggregatedRun:
    """A run folded into windows: the arrays the three tiers of the playback read.

    One row per window and one column per node, the stations first and the terminals after them.
    None of it is a model of the contract: a frame is made from it only when it is asked for.
    """

    run_id: str
    window_ms: int
    duration_s: float
    scenario_id: str
    engine_backend: EngineBackendKind
    confidence_level: ConfidenceLevel
    nodes: tuple[PlaybackNodeInfo, ...]
    stations: tuple[str, ...]
    terminals: tuple[str, ...]
    events: tuple[PlaybackEventMarker, ...]
    serving: dict[int, dict[str, str | None]]
    """For each window, each terminal's ``Serving Base Station`` as the run had it then."""
    records: tuple[PacketEventRecord, ...]
    record_window: npt.NDArray[np.int64]
    """The window of each packet record, by the record's index."""
    prb: tuple[tuple[int, PrbAllocationEntry], ...]
    """Every ``Physical Resource Block`` span the engine traced, each with its window."""
    handovers: tuple[tuple[int, HandoverEventRecord], ...]
    columns: dict[str, Any]
    handovers_by_window: dict[int, tuple[HandoverEventRecord, ...]] = field(default_factory=dict)
    traces_prb_blocks: Mapping[str, int] = field(default_factory=dict)
    """``Physical Resource Block`` s in a slot, by the station whose interface schedules them."""
    traces_prb_slot_s: Mapping[str, float] = field(default_factory=dict)
    """Length of a slot of each such station's interface, in seconds."""
    traces_uplink_granting: frozenset[str] = field(default_factory=frozenset)
    """The nodes one of whose Radio Interfaces mounts ``mac.ul_grant.v1``."""

    @property
    def window_s(self) -> float:
        return self.window_ms / 1000.0

    @property
    def frame_count(self) -> int:
        return int(self.columns["transmissions"].shape[0])

    @property
    def names(self) -> tuple[str, ...]:
        """Every node of the run's columns: the stations, then the terminals."""
        return (*self.stations, *self.terminals)

    def frame(self, index: int) -> PlaybackFrame:
        """One window of the run, as the playback draws it."""
        if not 0 <= index < self.frame_count:
            raise IndexError(f"window {index} is not one of the {self.frame_count} of this run")
        return _frame(self, index)

    def resources(self) -> tuple[StationResources, ...]:
        """What each ``Base Station`` was granted and carried over the whole run, in station order.

        The blocks a station granted are those of every ``prb_allocation`` its scheduler traced,
        and the blocks it had are those of every slot of the run: a station that schedules no
        blocks had none and granted none. The payload is the one :class:`StationResources` describes
        for how the station's access is scheduled; it is divided by the blocks only where there
        are any.
        """
        granting = self.traces_uplink_granting
        return tuple(
            StationResources(
                node_id=node_id,
                prb_granted=int(round(self.columns["prb_granted"][:, column].sum())),
                prb_available=_blocks_available(self, node_id),
                payload_delivered_bytes=int(
                    round(
                        self.columns["access_bytes" if node_id in granting else "downlink_bytes"][
                            :, column
                        ].sum()
                    )
                ),
            )
            for column, node_id in enumerate(self.stations)
        )

    def detail(self, window_idx: int, node_id: str) -> PlaybackDetailResponse:
        """One node in one window: its ``Physical Resource Block`` s and its packets."""
        if not 0 <= window_idx < self.frame_count:
            raise IndexError(
                f"window {window_idx} is not one of the {self.frame_count} of this run"
            )
        return PlaybackDetailResponse(
            run_id=self.run_id,
            window_idx=window_idx,
            node_id=node_id,
            prb_allocations=tuple(
                entry
                for window, entry in self.prb
                if window == window_idx and entry.node_id == node_id
            ),
            packets=tuple(
                self.records[which]
                for which in np.flatnonzero(
                    (self.record_window == window_idx)
                    & (
                        (self.columns["record_src"] == node_id)
                        | (self.columns["record_dst"] == node_id)
                    )
                )
            ),
        )


def aggregate_run(traces: RunTraces, *, window_ms: int = DEFAULT_WINDOW_MS) -> AggregatedRun:
    """Fold ``traces`` into windows of ``window_ms`` milliseconds.

    The windows tile the run from its first instant to its last, the last one shorter where the
    length does not divide evenly; a record dated past the end lies in the last window. The node
    columns are every ``Base Station`` and every ``Terminal Node`` of the run's scenario, in id
    order; where the scenario cannot be read, they are whoever the packet trace names.

    ``window_ms`` is a whole number of milliseconds from :data:`MIN_WINDOW_MS` to
    :data:`MAX_WINDOW_MS`, and folding the run into windows of it must take no more than
    :data:`MAX_REPLAY_CELLS` cells; either is refused with :class:`SchemaValidationError` before
    the run's first array is made.
    """
    if (
        not isinstance(window_ms, int)
        or isinstance(window_ms, bool)
        or not MIN_WINDOW_MS <= window_ms <= MAX_WINDOW_MS
    ):
        raise SchemaValidationError(
            f"a statistics window is a whole number of milliseconds from {MIN_WINDOW_MS} to"
            f" {MAX_WINDOW_MS}, not {window_ms!r}",
            details={"window_ms": str(window_ms), "reason": "window_out_of_range"},
        )
    return _Folder(traces, window_ms).fold()


class _Folder:
    """Folds one run's traces into windows; one instance per aggregation."""

    def __init__(self, traces: RunTraces, window_ms: int) -> None:
        self.traces = traces
        self.window_ms = window_ms
        self.window_s = window_ms / 1000.0
        manifest = traces.manifest
        self.manifest = manifest
        scenario = traces.scenario
        records = traces.records
        if scenario is not None:
            self.stations, self.terminals, self.roles = _cast_of(scenario)
            self.duration_s = float(scenario.duration_s)
        else:
            named = sorted({r.src_node_id for r in records} | {r.dst_node_id for r in records})
            stations = {r.src_node_id for r in records if r.lineage.hop_id > 0}
            self.stations = tuple(name for name in named if name in stations)
            self.terminals = tuple(name for name in named if name not in stations)
            self.roles = {name: NodeRole.TERMINAL for name in named}
            self.duration_s = max((r.sim_time_s for r in records), default=0.0) + self.window_s
        self.names = (*self.stations, *self.terminals)
        self.column = {name: index for index, name in enumerate(self.names)}
        self.station_column = {name: index for index, name in enumerate(self.stations)}
        self.terminal_column = {
            name: index + len(self.stations) for index, name in enumerate(self.terminals)
        }
        self.frame_count = max(1, int(math.ceil(self.duration_s / self.window_s - 1e-9)))
        self.shape = (self.frame_count, len(self.names))
        cells = self.frame_count * max(len(self.names), 1)
        if cells > MAX_REPLAY_CELLS:
            raise SchemaValidationError(
                f"folding this run into windows of {window_ms} ms takes {cells} cells, and one"
                f" aggregation holds at most {MAX_REPLAY_CELLS}: widen the window",
                details={
                    "window_ms": window_ms,
                    "cells": cells,
                    "max_cells": MAX_REPLAY_CELLS,
                    "reason": "playback_too_large",
                },
            )
        self.c: dict[str, Any] = {}
        self.serving: dict[int, dict[str, str | None]] = {}

    def zeros(self) -> Array:
        return np.zeros(self.shape, dtype=np.float64)

    def window_of(self, sim_time_s: float) -> int:
        return min(int(sim_time_s // self.window_s), self.frame_count - 1)

    def fold(self) -> AggregatedRun:
        c = self.c
        # One value per window: the network's own totals.
        for name in (
            "transmissions",
            "successes",
            "sinr_sum",
            "sinr_count",
            "decisions",
            "fallbacks",
            "jammer_on",
            "faults",
        ):
            c[name] = np.zeros(self.frame_count, dtype=np.float64)
        # A value per window and per node.
        for name in (
            "attached",
            "downlink_bytes",
            "uplink_bytes",
            "access_bytes",
            "prb_utilization",
            "load",
            "throughput",
            "queue",
            "lost",
            "retransmissions",
            "latency_sum",
            "latency_count",
            "prb_used",
            "prb_granted",
            "handovers",
            "rsrp",
            "radio_count",
        ):
            c[name] = self.zeros()
        c["online"] = np.ones(self.shape, dtype=np.float64)
        c["sinr"] = self.zeros()
        c["rsrp"] = self.zeros()
        c["occluded"] = np.zeros(self.shape, dtype=bool)
        c["occluding"] = [[() for _ in self.names] for _ in range(self.frame_count)]
        c["position"] = np.zeros((*self.shape, 3), dtype=np.float64)
        self.handovers: list[tuple[int, HandoverEventRecord]] = []
        self.prb: list[tuple[int, PrbAllocationEntry]] = []
        self._packets()
        self._events()
        self._replay()
        self._serving_and_positions()
        self._occlusions()
        self._prb_load()
        handovers_by_window_lists: dict[int, list[HandoverEventRecord]] = {}
        for window, record in self.handovers:
            handovers_by_window_lists.setdefault(window, []).append(record)
        return AggregatedRun(
            run_id=self.manifest.run_id,
            window_ms=self.window_ms,
            duration_s=self.duration_s,
            scenario_id=self.manifest.scenario_id,
            engine_backend=self.manifest.engine_backend,
            confidence_level=self.manifest.confidence_level,
            nodes=tuple(self._node_info()),
            stations=self.stations,
            terminals=self.terminals,
            events=self._markers(),
            serving=self.serving,
            records=self.traces.records,
            record_window=c["record_window"],
            prb=tuple(self.prb),
            handovers=tuple(self.handovers),
            columns=c,
            handovers_by_window={
                window: tuple(items) for window, items in handovers_by_window_lists.items()
            },
            traces_prb_blocks=dict(self.traces.prb_blocks),
            traces_prb_slot_s=dict(self.traces.prb_slot_s),
            traces_uplink_granting=frozenset(self.traces.uplink_granting),
        )

    # -- the packet trace --------------------------------------------------------

    def _packets(self) -> None:
        c, records = self.c, self.traces.records
        count = len(records)
        empty = np.zeros(0, dtype=np.int64)
        if not count:
            c["record_window"] = empty
            c["record_src"] = np.zeros(0, dtype=object)
            c["record_dst"] = np.zeros(0, dtype=object)
            c["failures"] = {}
            return
        windows = np.minimum(
            np.fromiter((r.sim_time_s for r in records), dtype=np.float64, count=count)
            // self.window_s,
            self.frame_count - 1,
        ).astype(np.int64)
        src = np.fromiter(
            (self.column.get(r.src_node_id, -1) for r in records), dtype=np.int64, count=count
        )
        dst = np.fromiter(
            (self.column.get(r.dst_node_id, -1) for r in records), dtype=np.int64, count=count
        )
        c["record_window"], c["record_src"], c["record_dst"] = (
            windows,
            np.array([r.src_node_id for r in records], dtype=object),
            np.array([r.dst_node_id for r in records], dtype=object),
        )
        c["transmissions"] = np.bincount(windows, minlength=self.frame_count).astype(np.float64)
        delivered = np.fromiter((r.delivered_hop for r in records), dtype=bool, count=count)
        c["successes"] = np.bincount(windows, weights=delivered, minlength=self.frame_count)
        sinr = np.array(
            [np.nan if r.effective_sinr_db is None else r.effective_sinr_db for r in records]
        )
        finite = np.isfinite(sinr)
        c["sinr_sum"] = np.bincount(
            windows, weights=np.where(finite, sinr, 0.0), minlength=self.frame_count
        )
        c["sinr_count"] = np.bincount(windows, weights=finite, minlength=self.frame_count)
        c["failures"] = {
            reason.value: np.bincount(
                windows,
                weights=np.fromiter(
                    (r.failure_reason is reason for r in records), dtype=bool, count=count
                ),
                minlength=self.frame_count,
            )
            for reason in FailureReasonCode
        }
        size = np.array([self._size_of(r.lineage.flow_id) for r in records], dtype=np.float64)
        # A base station's throughput: what it sent that arrived, and what was sent to it.
        for target, ends in (("downlink_bytes", src), ("uplink_bytes", dst)):
            keep = (ends >= 0) & delivered & (ends < len(self.stations))
            c[target] += self._cells(windows[keep], ends[keep], size[keep])
        # A terminal attached to a station: the two had a hop between them in the window.
        station_to_terminal = (src >= 0) & (src < len(self.stations)) & (dst >= len(self.stations))
        terminal_to_station = (dst >= 0) & (dst < len(self.stations)) & (src >= len(self.stations))
        one_is_station = station_to_terminal | terminal_to_station
        station_end_of = np.where(src < len(self.stations), src, dst)
        station_end = station_end_of[one_is_station]
        terminal_end = np.where(src < len(self.stations), dst, src)[one_is_station]
        # What a station delivered to a terminal, and what a terminal sent it that the station
        # then handed on intact: its payload. A hop between two stations is counted for neither.
        arrived_here = terminal_to_station & delivered
        access = (station_to_terminal | (arrived_here & self._handed_on(arrived_here))) & delivered
        c["access_bytes"] += self._cells(windows[access], station_end_of[access], size[access])
        pairs = np.unique(
            np.stack((windows[one_is_station], station_end, terminal_end), axis=1), axis=0
        )
        attached = np.bincount(
            pairs[:, 0] * len(self.stations) + pairs[:, 1],
            minlength=self.frame_count * max(len(self.stations), 1),
        ).astype(np.float64)
        if len(self.stations):
            c["attached"][:, : len(self.stations)] += attached.reshape(
                self.frame_count, len(self.stations)
            )
        # A terminal's effective throughput and delay: a packet is counted once, when it arrives
        # intact at its final destination, for the terminal at either end of its flow.
        first = np.full(count, np.inf)
        done = np.full(count, np.nan)
        seen: set[tuple[str, str]] = set()
        arrived: set[tuple[str, str]] = set()
        last_window: dict[tuple[str, str], int] = {}
        for which, record in enumerate(records):
            packet = (record.lineage.flow_id, record.lineage.flow_packet_id)
            seen.add(packet)
            last_window[packet] = int(windows[which])
            if record.sim_time_s < first[which]:
                first[which] = record.sim_time_s
            if record.delivered_e2e:
                arrived.add(packet)
                done[which] = record.sim_time_s
        self._packet_accounting(size, windows, done, first, arrived, last_window)
        self._radio(windows, src, dst, sinr)
        self._retransmissions(windows, src, dst)

    def _handed_on(self, arrived: npt.NDArray[np.bool_]) -> npt.NDArray[np.bool_]:
        """Whether each hop that arrived at a station from a terminal was handed on by the station.

        A station that grants the uplink delivers what a terminal sends it only by handing the
        packet on: the hop the station then makes with it must have arrived. Where the station is
        where the packet was bound for, the hop that reached it is the delivery. A packet the
        station lost on its way on, or still holds when the run ends, was not handed on.

        ``arrived`` marks the hops that arrived; the answer is ``True`` only where it does.
        """
        records = self.traces.records
        arrived_hops = {
            (record.lineage.flow_packet_id, record.lineage.hop_id)
            for record in records
            if record.delivered_hop
        }
        handed_on = np.zeros(len(records), dtype=bool)
        for which in np.flatnonzero(arrived):
            record = records[which]
            handed_on[which] = record.delivered_e2e or (
                (record.lineage.flow_packet_id, record.lineage.hop_id + 1) in arrived_hops
            )
        return handed_on

    def _cells(
        self, windows: npt.NDArray[np.int64], nodes: npt.NDArray[np.int64], weights: Any
    ) -> Array:
        width = max(int(nodes.max()) + 1 if len(nodes) else 0, 1)
        flat = np.bincount(
            windows * width + nodes, weights=weights, minlength=self.frame_count * width
        ).astype(np.float64)
        summed = np.zeros(self.shape)
        summed[:, :width] = flat.reshape(self.frame_count, width)[:, : summed.shape[1]]
        return summed

    def _size_of(self, flow_id: str) -> int:
        scenario = self.traces.scenario
        flow = scenario.traffic_flows.get(flow_id) if scenario is not None else None
        return int(flow.packet_size_bytes) if flow is not None else 0

    def _terminals_of(self, flow_id: str) -> list[int]:
        """The columns of the terminals at the two ends of a flow."""
        scenario = self.traces.scenario
        flow = scenario.traffic_flows.get(flow_id) if scenario is not None else None
        if flow is None:
            return []
        return [
            self.terminal_column[end]
            for end in (flow.src_node_id, flow.dst_node_id)
            if end in self.terminal_column
        ]

    def _packet_accounting(
        self,
        size: npt.NDArray[np.float64],
        windows: npt.NDArray[np.int64],
        done: npt.NDArray[np.float64],
        first: npt.NDArray[np.float64],
        arrived: set[tuple[str, str]],
        last_window: dict[tuple[str, str], int],
    ) -> None:
        """A terminal's effective throughput, delay, lost packets and queue, packet by packet."""
        c, records = self.c, self.traces.records
        sent: dict[int, set[tuple[str, str]]] = {}
        sent_at: dict[int, list[float]] = {}
        for which, record in enumerate(records):
            ends = self._terminals_of(record.lineage.flow_id)
            if np.isfinite(done[which]):
                window = int(windows[which])
                for end in dict.fromkeys(ends):  # a terminal at both ends is counted once
                    c["throughput"][window, end] += size[which]
                    c["latency_sum"][window, end] += done[which] - first[which]
                    c["latency_count"][window, end] += 1.0
            column = self.terminal_column.get(record.src_node_id)
            if column is not None:
                packet = (record.lineage.flow_id, record.lineage.flow_packet_id)
                if packet not in sent.setdefault(column, set()):
                    sent[column].add(packet)
                    sent_at.setdefault(column, []).append(record.sim_time_s)
        for packet, window in last_window.items():
            if packet not in arrived:
                for end in self._terminals_of(packet[0]):
                    c["lost"][window, end] += 1.0
        self._queues(sent_at)

    def _queues(self, sent_at: Mapping[int, Sequence[float]]) -> None:
        """Each terminal's queue at the end of every window: the packets its constant-rate flows
        had generated by then that it had not yet put on the air. A flow whose arrivals are drawn
        at random leaves no count to subtract, so it adds nothing: a queue the engine did not
        trace is reported empty rather than guessed."""
        scenario = self.traces.scenario
        if scenario is None:
            return
        generated: dict[int, list[float]] = {}
        for flow in scenario.traffic_flows.values():
            column = self.terminal_column.get(flow.src_node_id)
            if column is None or flow.model.type != "traffic.cbr.v1":
                continue
            rate_pps = float(flow.model.params.get("rate_pps", 0.0))
            if rate_pps <= 0.0:
                continue
            count = max(int(math.floor((flow.stop_s - flow.start_s) * rate_pps + 1e-9)) + 1, 0)
            generated.setdefault(column, []).extend(
                flow.start_s + index / rate_pps for index in range(count)
            )
        for column, arrivals in generated.items():
            arrivals.sort()
            departures = sorted(sent_at.get(column, ()))
            waiting = cursor = 0
            for window in range(self.frame_count):
                until = (window + 1) * self.window_s
                # A packet generated at the window's very end belongs to the next one; the
                # margin keeps a sum of fractions from moving it across that edge.
                while waiting < len(arrivals) and arrivals[waiting] < until - 1e-9:
                    waiting += 1
                while cursor < len(departures) and departures[cursor] < until:
                    cursor += 1
                self.c["queue"][window, column] = float(max(waiting - cursor, 0))

    def _radio(
        self,
        windows: npt.NDArray[np.int64],
        src: npt.NDArray[np.int64],
        dst: npt.NDArray[np.int64],
        sinr: npt.NDArray[np.float64],
    ) -> None:
        """What a terminal heard: the mean SINR and the mean received power of the hops that
        reached it in the window; of the hops it sent, in a window where none did."""
        c = self.c
        received = (dst >= len(self.stations)) & (dst >= 0)
        rsrp = np.array(
            [np.nan if r.rx_power_dbm is None else r.rx_power_dbm for r in self.traces.records]
        )
        for mask, ends in ((received, dst), (~received & (src >= len(self.stations)), src)):
            finite = mask & np.isfinite(sinr)
            c["sinr"][:, :] += self._cells(
                windows[finite], ends[finite], np.where(finite, sinr, 0.0)[finite]
            )
            c["rsrp"][:, :] += self._cells(
                windows[mask & np.isfinite(rsrp)],
                ends[mask & np.isfinite(rsrp)],
                rsrp[mask & np.isfinite(rsrp)],
            )
            c["radio_count"] += self._cells(windows[mask], ends[mask], np.ones(int(mask.sum())))

    def _retransmissions(
        self, windows: npt.NDArray[np.int64], src: npt.NDArray[np.int64], dst: npt.NDArray[np.int64]
    ) -> None:
        again = np.fromiter(
            (r.lineage.attempt_id > 1 for r in self.traces.records),
            dtype=bool,
            count=len(self.traces.records),
        )
        for ends in (src, dst):
            keep = again & (ends >= len(self.stations)) & (ends >= 0)
            self.c["retransmissions"] += self._cells(
                windows[keep], ends[keep], np.ones(int(keep.sum()))
            )

    # -- the engine's events -----------------------------------------------------------

    def _events(self) -> None:
        c = self.c
        busy: dict[tuple[int, str], set[int]] = {}
        granted: dict[tuple[int, str], int] = {}
        measurements: dict[str, list[tuple[float, str | None]]] = {}
        online: dict[str, list[tuple[float, bool]]] = {}
        jamming: dict[str, list[tuple[float, bool]]] = {}
        for event in self.traces.events:
            kind, at, payload = event.event_kind, event.sim_time_s, event.payload
            if kind == _PRB_ALLOCATION_EVENT:
                try:
                    entry = PrbAllocationEntry.model_validate(
                        {key: payload[key] for key in _PRB_ENTRY_FIELDS}
                    )
                except (KeyError, ValueError):
                    continue
                window = self.window_of(at)
                self.prb.append((window, entry))
                column = self.column.get(entry.node_id)
                if column is not None:
                    c["prb_used"][window, column] += entry.prb_count
                # The event is addressed to the interface that scheduled the slot, as
                # ``iface:<node>:<interface>``: that is the station whose load it measures.
                scheduler = event.target_id.removeprefix("iface:").partition(":")[0]
                busy.setdefault((window, scheduler), set()).add(entry.slot_index)
                granted[(window, scheduler)] = granted.get((window, scheduler), 0) + entry.prb_count
                granted_column = self.station_column.get(scheduler)
                if granted_column is not None:
                    c["prb_granted"][window, granted_column] += entry.prb_count
            elif kind == _HANDOVER_EVENT:
                record = _handover_of(at, event.target_id, payload)
                if record is None:
                    continue
                window = self.window_of(at)
                self.handovers.append((window, record))
                column = self.terminal_column.get(record.node_id)
                if column is not None:
                    c["handovers"][window, column] += 1.0
            elif kind == _MEASUREMENT_EVENT:
                measurements.setdefault(event.target_id.removeprefix(_NODE_PREFIX), []).append(
                    (at, payload.get("serving_node_id"))
                )
            elif kind == _NODE_ENABLED_EVENT:
                node_id = str(payload.get("node_id", ""))
                online.setdefault(node_id, []).append((at, bool(payload.get("enabled"))))
            elif kind == _NODE_STATE_EVENT:
                node_id = str(payload.get("node_id", ""))
                online.setdefault(node_id, []).append((at, not bool(payload.get("failed"))))
                if payload.get("failed"):
                    c["faults"][self.window_of(at)] += 1.0
            elif kind == _JAMMER_STATE_EVENT:
                jamming.setdefault(str(payload.get("jammer_id", "")), []).append(
                    (at, bool(payload.get("active")))
                )
        self.busy = busy
        self.granted = granted
        # A jammer is traced by its edges — it starts, and it stops — so the windows it emitted
        # in are found from the time between them, not from the window of either.
        for edges in jamming.values():
            emitting_from: float | None = None
            for at, active in sorted(edges):
                if active and emitting_from is None:
                    emitting_from = at
                elif not active and emitting_from is not None:
                    _mark_interval(c["jammer_on"], emitting_from, at, self.window_s)
                    emitting_from = None
            if emitting_from is not None:
                _mark_interval(c["jammer_on"], emitting_from, self.duration_s, self.window_s)
        for node_id, timeline in online.items():
            column = self.station_column.get(node_id)
            if column is None:
                continue
            for window in range(self.frame_count):
                state = _state_at(timeline, (window + 1) * self.window_s)
                if state is not None:
                    c["online"][window, column] = 1.0 if state else 0.0
        self.measurements = measurements

    def _replay(self) -> None:
        for entry in self.traces.replay:
            window = self.window_of(entry.sim_time_s)
            self.c["decisions"][window] += 1.0
            self.c["fallbacks"][window] += float(entry.fallback_triggered)

    # -- who serves whom, and where each terminal stands ------------------------------------

    def _serving_and_positions(self) -> None:
        c = self.c
        static = _static_serving(self.traces.scenario, self.terminals)
        origin = self._origins = (
            {
                node_id: (
                    float(node.position_m[0]),
                    float(node.position_m[1]),
                    float(node.position_m[2]),
                )
                for node_id, node in self.traces.scenario.nodes.items()
            }
            if self.traces.scenario is not None
            else {}
        )
        for node_id in self.terminals:
            column = self.terminal_column[node_id]
            c["position"][:, column, :] = _positions(
                self.traces.scenario, node_id, self.frame_count, self.window_s, origin
            )
            served_by: str | None = static.get(node_id)
            history = self.measurements.get(node_id, [])
            cursor = 0
            moved = [record for _, record in self.handovers if record.node_id == node_id]
            for window in range(self.frame_count):
                end = (window + 1) * self.window_s
                while cursor < len(history) and history[cursor][0] < end:
                    served_by = history[cursor][1]
                    cursor += 1
                while moved and moved[0].sim_time_s < end:
                    served_by = moved.pop(0).target_station_id
                self.serving.setdefault(window, {})[node_id] = served_by
        for node_id in self.stations:
            column = self.station_column[node_id]
            start = origin.get(node_id)
            c["position"][0, column, :] = start if start is not None else (0.0, 0.0, 0.0)
            c["position"][:, column, :] = c["position"][0, column, :]
        self._static_serving = static

    def _occlusions(self) -> None:
        c = self.c
        for sample in self.traces.occlusions:
            window = self.window_of(sample.sim_time_s)
            for node_id in (sample.src_node_id, sample.dst_node_id):
                column = self.terminal_column.get(node_id)
                if column is None:
                    continue
                c["occluded"][window, column] = True
                c["occluding"][window][column] = tuple(
                    sorted({*c["occluding"][window][column], *sample.occluding_obstacle_ids})
                )

    def _prb_load(self) -> None:
        c = self.c
        for (window, node_id), slots in self.busy.items():
            column = self.station_column.get(node_id)
            blocks = self.traces.prb_blocks.get(node_id, 0)
            if column is None or not blocks:
                continue
            slot_s = self.traces.prb_slot_s.get(node_id, 0.001)
            slots_in_window = max(self.window_s / slot_s, 1.0)
            c["load"][window, column] = min(len(slots) / slots_in_window, 1.0)
            c["prb_utilization"][window, column] = min(
                self.granted.get((window, node_id), 0) / (slots_in_window * blocks), 1.0
            )

    # -- the static cast and the timeline ---------------------------------------------------

    def _node_info(self) -> Iterator[PlaybackNodeInfo]:
        scenario = self.traces.scenario
        for node_id in self.names:
            # Where the node starts, as its scenario places it — not where it stands in a window.
            start = self._origins.get(node_id)
            origin = start if start is not None else self.c["position"][0, self.column[node_id]]
            yield PlaybackNodeInfo(
                node_id=node_id,
                role=self.roles[node_id],
                terminal_type=(
                    scenario.nodes[node_id].metadata.get("terminal_type", "")
                    if scenario is not None and node_id in scenario.nodes
                    else ""
                ),
                position_m=_position(origin),
                serving_node_id=(
                    self._static_serving.get(node_id) if node_id in self.terminal_column else None
                ),
            )

    def _markers(self) -> tuple[PlaybackEventMarker, ...]:
        markers: list[PlaybackEventMarker] = []
        for _window, record in self.handovers:
            markers.append(
                PlaybackEventMarker(
                    sim_time_s=record.sim_time_s,
                    kind="handover",
                    node_id=record.node_id,
                    label=f"{record.node_id} to {record.target_station_id}",
                )
            )
        first_blocked: set[tuple[str, str]] = set()
        for sample in sorted(self.traces.occlusions, key=lambda item: item.sim_time_s):
            pair = (sample.src_node_id, sample.dst_node_id)
            if pair in first_blocked:
                continue  # a path blocked before is marked at its first blocking only
            first_blocked.add(pair)
            markers.append(
                PlaybackEventMarker(
                    sim_time_s=sample.sim_time_s,
                    kind="occlusion",
                    node_id=sample.dst_node_id,
                    label=", ".join(sample.occluding_obstacle_ids),
                )
            )
        for event in self.traces.events:
            if event.event_kind == _JAMMER_STATE_EVENT and event.payload.get("active"):
                markers.append(
                    PlaybackEventMarker(
                        sim_time_s=event.sim_time_s,
                        kind="interference",
                        node_id=event.payload.get("jammer_id"),
                        label="jammer on",
                    )
                )
            elif event.event_kind == _NODE_STATE_EVENT and event.payload.get("failed"):
                markers.append(
                    PlaybackEventMarker(
                        sim_time_s=event.sim_time_s,
                        kind="fault",
                        node_id=event.payload.get("node_id"),
                        label="node out of service",
                    )
                )
        instants: set[tuple[float, str, str]] = set()
        for entry in self.traces.replay:
            instant = (entry.sim_time_s, entry.stage_name, entry.instance_id)
            if instant in instants:
                continue
            instants.add(instant)
            markers.append(
                PlaybackEventMarker(
                    sim_time_s=entry.sim_time_s,
                    kind="control_decision",
                    node_id=entry.target_ids[0] if len(entry.target_ids) == 1 else None,
                    label=f"{entry.stage_name}/{entry.instance_id}",
                )
            )
        markers.sort(key=lambda marker: (marker.sim_time_s, marker.kind, marker.label))
        return tuple(markers)


def _frame(run: AggregatedRun, index: int) -> PlaybackFrame:
    c = run.columns
    window_s = run.window_s
    start = index * window_s
    online_row = c["online"][index].tolist()
    attached_row = c["attached"][index].tolist()
    downlink_row = c["downlink_bytes"][index].tolist()
    uplink_row = c["uplink_bytes"][index].tolist()
    prb_util_row = c["prb_utilization"][index].tolist()
    load_row = c["load"][index].tolist()
    stations = tuple(
        StationWindowSample.model_construct(
            node_id=node_id,
            online=bool(online_row[column]),
            attached_terminals=int(round(attached_row[column])),
            downlink_throughput_mbps=_mbps(downlink_row[column], window_s),
            uplink_throughput_mbps=_mbps(uplink_row[column], window_s),
            prb_utilization=_ratio(prb_util_row[column]),
            load=_ratio(load_row[column]),
        )
        for column, node_id in enumerate(run.stations)
    )
    serving_window = run.serving.get(index, {})
    position_row = c["position"][index].tolist()
    rsrp_row = c["rsrp"][index].tolist()
    sinr_row = c["sinr"][index].tolist()
    radio_row = c["radio_count"][index].tolist()
    throughput_row = c["throughput"][index].tolist()
    queue_row = c["queue"][index].tolist()
    lost_row = c["lost"][index].tolist()
    retrans_row = c["retransmissions"][index].tolist()
    lat_sum_row = c["latency_sum"][index].tolist()
    lat_cnt_row = c["latency_count"][index].tolist()
    occluded_row = c["occluded"][index].tolist()
    occluding_row = c["occluding"][index]
    prb_used_row = c["prb_used"][index].tolist()
    handover_row = c["handovers"][index].tolist()
    station_count = len(run.stations)
    terminals = tuple(
        TerminalWindowSample.model_construct(
            node_id=node_id,
            position_m=_position(position_row[column]),
            serving_node_id=serving_window.get(node_id),
            rsrp_dbm=_finite(rsrp_row[column] / radio_row[column]) if radio_row[column] else None,
            sinr_db=_finite(sinr_row[column] / radio_row[column]) if radio_row[column] else None,
            effective_throughput_mbps=_mbps(throughput_row[column], window_s),
            queue_depth=max(int(round(queue_row[column])), 0),
            lost_packets=int(round(lost_row[column])),
            retransmissions=int(round(retrans_row[column])),
            mean_latency_ms=(
                1000.0 * lat_sum_row[column] / lat_cnt_row[column] if lat_cnt_row[column] else None
            ),
            occluded=bool(occluded_row[column]),
            occluding_obstacle_ids=tuple(occluding_row[column]),
            prb_used=int(round(prb_used_row[column])),
            handover_count=int(round(handover_row[column])),
        )
        for column, node_id in enumerate(run.terminals, start=station_count)
    )
    sinr_count = float(c["sinr_count"][index])
    handovers = (
        run.handovers_by_window.get(index, ())
        if run.handovers_by_window or not run.handovers
        else tuple(record for window, record in run.handovers if window == index)
    )
    return PlaybackFrame.model_construct(
        window_index=index,
        start_s=start,
        stop_s=min(start + window_s, run.duration_s),
        network=SimulationMetricsSummary.model_construct(
            total_hop_transmissions=int(round(float(c["transmissions"][index]))),
            total_hop_successes=int(round(float(c["successes"][index]))),
            mean_sinr_db=float(c["sinr_sum"][index]) / sinr_count if sinr_count else None,
            failure_reason_counts={
                reason: int(round(float(counts[index])))
                for reason, counts in c["failures"].items()
                if counts[index]
            },
            control_decisions_count=int(round(float(c["decisions"][index]))),
            control_fallback_count=int(round(float(c["fallbacks"][index]))),
        ),
        stations=stations,
        terminals=terminals,
        handovers=handovers,
    )


def _mark_interval(
    column: npt.NDArray[np.float64], from_s: float, to_s: float, window_s: float
) -> None:
    """Count one in every window that the interval ``[from_s, to_s)`` runs through."""
    # The margins keep an instant that is exactly a window's start or end on the right side of it,
    # where a sum of fractions would put it a hair to the other.
    first = int(from_s / window_s + 1e-9)
    last = int(to_s / window_s - 1e-9) if to_s > from_s else first
    for window in range(first, min(last, len(column) - 1) + 1):
        column[window] += 1.0


def _cast_of(
    scenario: ScenarioSpec,
) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, NodeRole]]:
    roles = {
        node_id: scenario.node_profiles[node.profile_id].role
        for node_id, node in scenario.nodes.items()
        if node.profile_id in scenario.node_profiles
    }
    stations = tuple(sorted(n for n, role in roles.items() if role in _STATION_ROLES))
    terminals = tuple(sorted(n for n, role in roles.items() if role is NodeRole.TERMINAL))
    return stations, terminals, roles


def _static_serving(
    scenario: ScenarioSpec | None, terminals: Sequence[str]
) -> dict[str, str | None]:
    """Each terminal's ``Serving Base Station`` as its ``Logical Links`` name it, where the run
    traced no measurement of it: the station of its first access link, in link id order."""
    if scenario is None:
        return {}
    roles = {
        node_id: scenario.node_profiles[node.profile_id].role
        for node_id, node in scenario.nodes.items()
        if node.profile_id in scenario.node_profiles
    }
    serving: dict[str, str | None] = {}
    for link_id in sorted(scenario.logical_links):
        link = scenario.logical_links[link_id]
        if link.link_role is not LinkRole.ACCESS:
            continue
        for end, other in (
            (link.src_node_id, link.dst_node_id),
            (link.dst_node_id, link.src_node_id),
        ):
            if end in terminals and roles.get(other) in _STATION_ROLES and end not in serving:
                serving[end] = other
    return serving


def _positions(
    scenario: ScenarioSpec | None,
    node_id: str,
    frame_count: int,
    window_s: float,
    origin: Mapping[str, tuple[float, float, float]],
) -> npt.NDArray[np.float64]:
    """Where ``node_id`` stands in the middle of every window: an exact function of its mobility
    and of the virtual time, as the engine computes it."""
    start = np.array(origin.get(node_id, (0.0, 0.0, 0.0)), dtype=np.float64)
    positions = np.repeat(start[None, :], frame_count, axis=0)
    if scenario is None or node_id not in scenario.nodes:
        return positions
    profile = scenario.node_profiles.get(scenario.nodes[node_id].profile_id)
    if profile is None or profile.mobility.type == "mob.static.v1":
        return positions
    try:
        mobility = build_mobility(profile.mobility)
    except Exception:  # a mobility the engine would have refused is not one to place a node by
        return positions
    for window in range(frame_count):
        positions[window, :] = mobility.position_m(start, (window + 0.5) * window_s)
    return positions


def _state_at(timeline: Sequence[tuple[float, bool]], until_s: float) -> bool | None:
    """The last state a timeline records before ``until_s``, or ``None`` when it records none."""
    state: bool | None = None
    for at, value in timeline:
        if at >= until_s:
            break
        state = value
    return state


def _handover_of(
    at: float, target_id: str, payload: Mapping[str, Any]
) -> HandoverEventRecord | None:
    try:
        return HandoverEventRecord(
            sim_time_s=at,
            node_id=target_id.removeprefix(_NODE_PREFIX),
            previous_station_id=payload.get("previous_station_id"),
            target_station_id=str(payload["target_station_id"]),
            reason=str(payload.get("reason", "")),
        )
    except (KeyError, ValueError):
        return None


def _mbps(bits: float, window_s: float) -> float:
    """Megabits per second from bytes delivered over ``window_s``; never negative."""
    return max(float(bits) * 8.0 / 1e6 / window_s, 0.0) if window_s > 0.0 else 0.0


def _ratio(value: float) -> float:
    return min(max(float(value), 0.0), 1.0)


def _finite(value: Any) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None


def _position(value: Any) -> tuple[float, float, float]:
    x, y, z = (float(item) for item in value)
    if not all(math.isfinite(item) for item in (x, y, z)):
        return (0.0, 0.0, 0.0)
    return (x, y, z)


# ---------------------------------------------------------------------------
# The cache and the service
# ---------------------------------------------------------------------------


class AggregationCache:
    """Aggregated runs kept in memory, the most recently used first and never past a bound.

    The bound is a number of cells — a window of one node — so that one long run of a large
    network counts for as much as it holds. A run is kept under its id and its window length, and
    no two runs share an entry. Safe to use from any thread.
    """

    def __init__(self, max_cells: int = 4_000_000) -> None:
        if max_cells < 1:
            raise ValueError("an aggregation cache holds at least one cell")
        self._max_cells = max_cells
        self._lock = threading.Lock()
        self._runs: dict[tuple[str, int], AggregatedRun] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._runs)

    def get(self, run_id: str, window_ms: int) -> AggregatedRun | None:
        with self._lock:
            run = self._runs.get((run_id, window_ms))
            if run is not None:  # most recently used last, and evicted first when it is oldest
                del self._runs[(run_id, window_ms)]
                self._runs[(run_id, window_ms)] = run
            return run

    def put(self, run: AggregatedRun) -> AggregatedRun:
        with self._lock:
            self._runs[(run.run_id, run.window_ms)] = run
            while len(self._runs) > 1 and self._cells() > self._max_cells:
                oldest = next(iter(self._runs))
                del self._runs[oldest]
        return run

    def clear(self) -> None:
        """Let go of every aggregated run."""
        with self._lock:
            self._runs.clear()

    def _cells(self) -> int:
        return sum(
            run.frame_count * (len(run.records) + len(run.names) + 1) for run in self._runs.values()
        )


class TwinReplayService:
    """The playback of runs: a run folded into windows once, then read in three tiers."""

    def __init__(self, store: ArtifactStore, *, cache: AggregationCache | None = None) -> None:
        """
        ``store`` is where the runs' traces and plans are read from, each verified against the
        checksum its ``RunManifest`` records. ``cache`` keeps what was folded; one is made when
        none is given, and a cache may be shared with the analysis a job runs when its run ends.
        """
        self._store = store
        self._cache = cache if cache is not None else AggregationCache()

    @property
    def cache(self) -> AggregationCache:
        """What this service folded and kept, in memory and bounded."""
        return self._cache

    def aggregate(self, run_id: str, manifest: RunManifest, *, window_ms: int) -> AggregatedRun:
        """The run folded into windows of ``window_ms`` milliseconds: from the cache when it was
        folded already, and from its traces otherwise."""
        folded = self._cache.get(run_id, window_ms)
        if folded is None:
            folded = self._cache.put(
                aggregate_run(read_run_traces(manifest, self._store), window_ms=window_ms)
            )
        return folded

    def keep(self, run: AggregatedRun) -> None:
        """Keep a run already folded — by the analysis of the job that made it."""
        self._cache.put(run)

    def get_playback_meta(
        self, run_id: str, manifest: RunManifest, *, window_ms: int = DEFAULT_WINDOW_MS
    ) -> PlaybackMeta:
        """The shape of the run and its static cast: the first tier of the playback."""
        return _meta_of(self.aggregate(run_id, manifest, window_ms=window_ms))

    def get_playback_frames(
        self,
        run_id: str,
        manifest: RunManifest,
        *,
        from_idx: int = 0,
        limit: int = 50,
        window_ms: int = DEFAULT_WINDOW_MS,
    ) -> PlaybackFramesPage:
        """One page of windows read from ``from_idx``: the second tier of the playback."""
        if from_idx < 0:
            raise ValueError("a page of frames starts at a window of the run, counted from zero")
        if limit < 1:
            raise ValueError(f"a page holds at least one frame, not {limit}")
        folded = self.aggregate(run_id, manifest, window_ms=window_ms)
        frames = tuple(
            folded.frame(index)
            for index in range(from_idx, min(from_idx + limit, folded.frame_count))
        )
        next_from = from_idx + len(frames)
        return PlaybackFramesPage.model_construct(
            run_id=run_id,
            from_idx=from_idx,
            limit=limit,
            total_frames=folded.frame_count,
            frames=frames,
            next_from_idx=next_from if next_from < folded.frame_count else None,
        )

    def get_playback_detail(
        self,
        run_id: str,
        manifest: RunManifest,
        window_idx: int,
        node_id: str,
        *,
        window_ms: int = DEFAULT_WINDOW_MS,
    ) -> PlaybackDetailResponse:
        """One node in one window — its ``Physical Resource Block`` s and its packets — which is
        the third tier, read only when it is asked for."""
        return self.aggregate(run_id, manifest, window_ms=window_ms).detail(window_idx, node_id)


def _meta_of(run: AggregatedRun) -> PlaybackMeta:
    return PlaybackMeta(
        run_id=run.run_id,
        scenario_id=run.scenario_id,
        duration_s=run.duration_s if run.duration_s > 0.0 else run.window_s,
        window_ms=run.window_ms,
        frame_count=run.frame_count,
        engine_backend=run.engine_backend,
        confidence_level=run.confidence_level,
        nodes=run.nodes,
        events=run.events,
    )
