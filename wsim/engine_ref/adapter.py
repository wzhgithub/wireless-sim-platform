"""``ReferenceDiscreteEventAdapter`` — the ``SimulationEngineAdapter`` implemented in Python/NumPy.

The adapter is a thin seam over :class:`~wsim.engine_ref.world.SimulationWorld`: it loads the
``Materialized IR`` files of a ``BuildPlan`` through the four canonical readers, builds one
isolated world per ``prepare`` call, and forwards the engine protocol to it.

``ir_paths`` maps ``MaterializedIrArtifact.ir_id`` to a local Parquet file; the runner resolves
those paths from the ``ArtifactStore`` after verifying each artifact's ``sha256``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from wsim.contracts import (
    BuildPlan,
    CapabilityMismatchError,
    ControlKnobSpec,
    CpuArch,
    EngineCapabilityManifest,
    SemanticValidationError,
    SimulationRunOutput,
    SimViewSnapshot,
    WsimError,
    sha256_canonical,
)
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.capability import (
    ADAPTER_VERSION,
    NS3_BASELINE_ID,
    reference_capability_manifest,
)
from wsim.engine_ref.dual_graph import CouplingEdge
from wsim.engine_ref.ir_readers import (
    AntennaGainGrid,
    ChannelTraceStore,
    DiscreteEventSchedule,
    PerLookupTable,
    load_ir,
)
from wsim.engine_ref.knob_runtime import schedule_knob_commit
from wsim.engine_ref.world import LoadedIrs, SimulationWorld
from wsim.runtime.trace import TraceEvent

#: Default interval between two full rebuilds of the ``Interference Coupling`` graph while nodes
#: move or traced coupling losses change over time.
DEFAULT_COUPLING_REFRESH_INTERVAL_S = 0.1


class ReferenceDiscreteEventAdapter:
    """Deterministic reference ``Simulation Engine`` for local verification and oracle checks."""

    def __init__(
        self,
        *,
        phy: PhyConfig | None = None,
        coupling_refresh_interval_s: float = DEFAULT_COUPLING_REFRESH_INTERVAL_S,
        cpu_arch: CpuArch | None = None,
    ) -> None:
        if coupling_refresh_interval_s <= 0.0:
            raise ValueError("coupling_refresh_interval_s must be positive")
        self._phy = phy if phy is not None else PhyConfig()
        self._refresh_interval_s = coupling_refresh_interval_s
        self._manifest = reference_capability_manifest(cpu_arch=cpu_arch)
        self._world: SimulationWorld | None = None

    def __repr__(self) -> str:
        state = "unprepared" if self._world is None else f"t={self._world.now:g}s"
        return f"{type(self).__name__}({state})"

    # -- SimulationEngineAdapter ------------------------------------------------

    def capability_manifest(self) -> EngineCapabilityManifest:
        return self._manifest

    def engine_image_digest(self) -> str:
        """Content digest of the engine build: identity, PHY numerics, capability manifest."""
        return "sha256:" + sha256_canonical(
            {
                "adapter": type(self).__name__,
                "adapter_version": ADAPTER_VERSION,
                "ns3_baseline_id": NS3_BASELINE_ID,
                "engine_capability_api": self._manifest.engine_capability_api,
                "phy": asdict(self._phy),
                "coupling_refresh_interval_s": self._refresh_interval_s,
            }
        )

    def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
        """Build an isolated simulation world for ``build_plan``; replaces any previous one."""
        self._world = SimulationWorld(
            build_plan,
            irs=self._load_irs(build_plan, ir_paths),
            seed=seed,
            phy=self._phy,
            knobs=self._knobs(),
            coupling_refresh_interval_s=self._refresh_interval_s,
        )

    def step_until(self, target_time_s: float) -> None:
        self._require_world().run_until(target_time_s)

    def snapshot_views(self, target_ids: Sequence[str]) -> dict[str, SimViewSnapshot]:
        world = self._require_world()
        return {target_id: world.snapshot(target_id) for target_id in target_ids}

    def apply_knob_commit(self, commit: Any) -> None:
        schedule_knob_commit(self._require_world(), commit)

    def collect_results(self) -> SimulationRunOutput:
        return self._require_world().results()

    def close(self) -> None:
        """Release the world of the run this adapter executed; the adapter can be prepared again."""
        self._world = None

    # -- reference-engine specifics ----------------------------------------------

    @property
    def current_time_s(self) -> float:
        """Virtual time the engine has settled."""
        return self._require_world().now

    def collect_trace_events(self) -> tuple[TraceEvent, ...]:
        """Every engine event emitted so far, in virtual-time order."""
        return tuple(self._require_world().events)

    def coupling_edges(self) -> tuple[CouplingEdge, ...]:
        """The current ``Interference Coupling`` graph, for audits and golden-case checks."""
        return self._require_world().coupling_edges()

    # -- internals ------------------------------------------------------------------

    def _require_world(self) -> SimulationWorld:
        if self._world is None:
            raise WsimError(
                "ReferenceDiscreteEventAdapter was not prepared: call prepare() with a BuildPlan"
                " first",
                details={"reason": "engine_not_prepared"},
            )
        return self._world

    def _knobs(self) -> dict[str, ControlKnobSpec]:
        return {knob.knob_id: knob for knob in self._manifest.knobs}

    def _load_irs(self, build_plan: BuildPlan, ir_paths: dict[str, Path]) -> LoadedIrs:
        """Read every ``Materialized IR`` of the plan with the reader of its kind."""
        unknown = sorted(set(ir_paths) - {item.ir_id for item in build_plan.materialized_irs})
        if unknown:
            raise SemanticValidationError(
                "ir_paths holds Materialized IR files the BuildPlan does not reference:"
                f" {', '.join(unknown)}",
                details={"unknown_ir_ids": unknown},
            )
        grids: dict[str, AntennaGainGrid] = {}
        tables: dict[str, PerLookupTable] = {}
        stores: list[ChannelTraceStore] = []
        events: list[Any] = []
        for artifact in sorted(build_plan.materialized_irs, key=lambda item: item.ir_id):
            if artifact.kind not in self._manifest.supported_ir_versions:
                raise CapabilityMismatchError(
                    f"Materialized IR '{artifact.ir_id}' has kind '{artifact.kind.value}', which"
                    " the reference engine cannot read",
                    details={"ir_id": artifact.ir_id, "kind": artifact.kind.value},
                )
            path = ir_paths.get(artifact.ir_id)
            if path is None:
                raise SemanticValidationError(
                    f"no file was supplied for Materialized IR '{artifact.ir_id}'",
                    details={"ir_id": artifact.ir_id, "reason": "missing_ir_path"},
                )
            reader = load_ir(path, artifact.kind, ir_schema_version=artifact.ir_schema_version)
            if isinstance(reader, AntennaGainGrid):
                grids[artifact.ir_id] = reader
            elif isinstance(reader, PerLookupTable):
                tables[artifact.ir_id] = reader
            elif isinstance(reader, ChannelTraceStore):
                stores.append(reader)
            elif isinstance(reader, DiscreteEventSchedule):
                events.extend(reader.events)
        return LoadedIrs(
            antenna_grids=grids,
            per_tables=tables,
            trace_stores=tuple(stores),
            events=tuple(events),
        )
