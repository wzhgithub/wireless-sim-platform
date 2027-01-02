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
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    ControlKnobSpec,
    CpuArch,
    DataAssetKind,
    EngineCapabilityManifest,
    SchemaValidationError,
    SemanticValidationError,
    SimulationRunOutput,
    SimViewSnapshot,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.twin import HandoverEventRecord, PrbAllocationEntry
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.capability import (
    ADAPTER_VERSION,
    NS3_BASELINE_ID,
    reference_capability_manifest,
)
from wsim.engine_ref.checkpoint_state import (
    INFINITE_ALLOWED,
    STATE_FORMAT,
    check_state_header,
    export_state,
    import_state,
    measurement_period,
)
from wsim.engine_ref.dual_graph import CouplingEdge
from wsim.engine_ref.ir_readers import (
    AntennaGainGrid,
    ChannelTraceStore,
    DiscreteEventSchedule,
    EphemerisTraceStore,
    PerLookupTable,
    TrajectoryTraceStore,
    load_ir,
)
from wsim.engine_ref.knob_runtime import schedule_knob_commit
from wsim.engine_ref.satellites import SamplingBudget
from wsim.engine_ref.world import LoadedIrs, SimulationWorld
from wsim.runtime.checkpoint import Checkpoint, read_checkpoint, write_checkpoint
from wsim.runtime.trace import TraceEvent
from wsim.store.artifacts import _absolute_local_path, sha256_of_file

#: Default interval between two full rebuilds of the ``Interference Coupling`` graph while nodes
#: move or traced coupling losses change over time.
DEFAULT_COUPLING_REFRESH_INTERVAL_S = 0.1

#: Name the reference engine writes in the ``engine`` field of its checkpoints.
CHECKPOINT_ENGINE = "wsim.engine_ref.ReferenceDiscreteEventAdapter"


class ReferenceDiscreteEventAdapter:
    """Deterministic reference ``Simulation Engine`` for local verification and oracle checks."""

    def __init__(
        self,
        *,
        phy: PhyConfig | None = None,
        coupling_refresh_interval_s: float = DEFAULT_COUPLING_REFRESH_INTERVAL_S,
        cpu_arch: CpuArch | None = None,
        measurement_interval_s: float | None = None,
    ) -> None:
        if coupling_refresh_interval_s <= 0.0:
            raise ValueError("coupling_refresh_interval_s must be positive")
        if measurement_interval_s is not None and measurement_interval_s <= 0.0:
            raise ValueError("measurement_interval_s must be positive")
        self._phy = phy if phy is not None else PhyConfig()
        self._refresh_interval_s = coupling_refresh_interval_s
        #: Period the engine measures every node's neighbours on; ``None`` measures on demand.
        self._measurement_interval_s = measurement_interval_s
        self._manifest = reference_capability_manifest(cpu_arch=cpu_arch)
        self._world: SimulationWorld | None = None
        self._plan: BuildPlan | None = None
        self._irs: LoadedIrs | None = None
        self._seed = 0
        #: A checkpoint staged by ``load_checkpoint`` before ``prepare``, for ``prepare`` to resume.
        self._staged: Checkpoint | None = None
        self._asset_paths: dict[tuple[str, str], Path] = {}

    def set_asset_paths(self, asset_paths: dict[tuple[str, str], Path]) -> None:
        """Supply verified local paths for ``BuildPlan.resolved_assets`` keyed by ``(id, ver)``."""
        self._asset_paths = dict(asset_paths)

    def __repr__(self) -> str:
        state = "unprepared" if self._world is None else f"t={self._world.now:g}s"
        return f"{type(self).__name__}({state})"

    # -- SimulationEngineAdapter ------------------------------------------------

    def capability_manifest(self) -> EngineCapabilityManifest:
        return self._manifest

    def engine_image_digest(self) -> str:
        """Content digest of the engine build: identity, PHY numerics, capability manifest."""
        phy_payload = asdict(self._phy)
        if self._phy.eesm_beta_profile == "legacy_unity":
            phy_payload.pop("eesm_beta_profile", None)
        if not self._phy.use_nr_mcs_table:
            phy_payload.pop("use_nr_mcs_table", None)
            if self._phy.nr_reference_bandwidth_hz == 20e6:
                phy_payload.pop("nr_reference_bandwidth_hz", None)
        return "sha256:" + sha256_canonical(
            {
                "adapter": type(self).__name__,
                "adapter_version": ADAPTER_VERSION,
                "ns3_baseline_id": NS3_BASELINE_ID,
                "engine_capability_api": self._manifest.engine_capability_api,
                "phy": phy_payload,
                "coupling_refresh_interval_s": self._refresh_interval_s,
                # Only a measurement period that is not the default changes what a run produces,
                # so only then does it change the identity of the engine build.
                **(
                    {"measurement_interval_s": self._measurement_interval_s}
                    if self._measurement_interval_s is not None
                    else {}
                ),
            }
        )

    def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
        """Build an isolated simulation world for ``build_plan``; replaces any previous one.

        A checkpoint staged by :meth:`load_checkpoint` before this call is resumed here: the
        world is built from ``build_plan`` and then carries the run as it stood when the
        checkpoint was saved. The staged checkpoint is given up only once the run has been
        resumed from it: if it was not taken from ``build_plan``, it stays staged, and this raises.
        """
        self._plan, self._irs, self._seed = build_plan, self._load_irs(build_plan, ir_paths), seed
        if self._staged is None:
            self._world = self._build_world()
            return
        self._world = self._restored_world(self._staged)
        self._staged = None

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
        self._plan = None
        self._irs = None
        self._staged = None
        self._asset_paths = {}

    # -- CheckpointableEngineAdapter -----------------------------------------------

    def save_checkpoint(self, out_path: Path) -> tuple[float, str]:
        """Write the state of the run at the virtual time it has reached to ``out_path``; return
        that time and the SHA-256 of the file.

        The checkpoint carries what the run needs to go on, and what it produced so far only as
        counts: it stays small however long the run already was. An engine that was not prepared
        has no run to save.
        """
        world = self._require_world()
        tally = world.resume_tally
        return write_checkpoint(
            Path(out_path),
            engine=CHECKPOINT_ENGINE,
            sim_time_s=world.now,
            build_plan_digest=world.plan.build_plan_digest,
            base_seed=world.seed,
            packet_record_count=tally.packet_records + len(world.records),
            engine_event_count=tally.engine_events + len(world.events),
            state=export_state(world),
        )

    def load_checkpoint(self, checkpoint_path: Path, expected_sha256: str) -> float:
        """Take back the state a checkpoint holds, once its content matches ``expected_sha256``;
        return the virtual time it was taken at.

        Before :meth:`prepare`, the checkpoint is staged and ``prepare`` resumes the run from it.
        On an engine that is prepared, the run it holds is replaced by the checkpoint's: the plan
        and the ``Materialized IR`` of that run are used again, and the checkpoint must belong to
        the same ``BuildPlan`` and seed.
        """
        checkpoint = read_checkpoint(
            Path(checkpoint_path), expected_sha256, infinite_allowed=INFINITE_ALLOWED
        )
        if checkpoint.engine != CHECKPOINT_ENGINE:
            raise SchemaValidationError(
                f"the checkpoint was written by '{checkpoint.engine}', not by this engine"
                f" ({CHECKPOINT_ENGINE})",
                details={"reason": "foreign_checkpoint", "engine": checkpoint.engine},
            )
        if self._world is None:
            # Staged: what does not need the plan is checked now, so that a state that
            # contradicts its own checkpoint is refused before anything is prepared.
            check_state_header(checkpoint.state, sim_time_s=checkpoint.sim_time_s)
            self._staged = checkpoint
            return checkpoint.sim_time_s
        if self._plan is None or self._irs is None:
            raise WsimError(
                "ReferenceDiscreteEventAdapter holds a run but no BuildPlan to rebuild it from",
                details={"reason": "engine_without_plan"},
            )
        self._world = self._restored_world(checkpoint)
        return checkpoint.sim_time_s

    # -- reference-engine specifics ----------------------------------------------

    @property
    def current_time_s(self) -> float:
        """Virtual time the engine has settled."""
        return self._require_world().now

    def collect_trace_events(self) -> tuple[TraceEvent, ...]:
        """Every engine event the run emitted, in virtual-time order.

        For a run resumed from a checkpoint these are the events since the checkpoint: what came
        before is counted in the run's metrics and not kept.
        """
        return tuple(self._require_world().events)

    def coupling_edges(self) -> tuple[CouplingEdge, ...]:
        """The current ``Interference Coupling`` graph, for audits and golden-case checks."""
        return self._require_world().coupling_edges()

    def prb_allocations(self) -> tuple[PrbAllocationEntry, ...]:
        """Every ``Physical Resource Block`` allocation since the run started or was resumed,
        in slot order."""
        return tuple(self._require_world().prb_allocations)

    def handovers(self) -> tuple[HandoverEventRecord, ...]:
        """Every ``Cell Handover`` since the run started or was resumed, in virtual-time order."""
        return tuple(self._require_world().handovers)

    def satellite_sampling_budget(self) -> SamplingBudget:
        """What the run has spent on observing the satellites since it started or was resumed, by
        the rule of :mod:`wsim.engine_ref.satellites`: the satellite elevations the scans of the
        sky have computed, and the (node, satellite) pairs observed exactly. Both are zero for a
        run on the ground."""
        return self._require_world().satellites.sampling_budget()

    # -- internals ------------------------------------------------------------------

    def _require_world(self) -> SimulationWorld:
        if self._world is None:
            raise WsimError(
                "ReferenceDiscreteEventAdapter was not prepared: call prepare() with a BuildPlan"
                " first",
                details={"reason": "engine_not_prepared"},
            )
        return self._world

    def _build_world(self) -> SimulationWorld:
        """A fresh world for the plan this adapter was last given."""
        assert self._plan is not None and self._irs is not None
        return SimulationWorld(
            self._plan,
            irs=self._irs,
            seed=self._seed,
            phy=self._phy,
            knobs=self._knobs(),
            coupling_refresh_interval_s=self._refresh_interval_s,
            measurement_interval_s=self._measurement_interval_s,
        )

    def _restored_world(self, checkpoint: Checkpoint) -> SimulationWorld:
        """A fresh world for the plan, carrying the run the checkpoint saved."""
        if self._plan is None or self._irs is None:
            raise WsimError(
                "ReferenceDiscreteEventAdapter cannot resume a checkpoint before it is given a"
                " BuildPlan",
                details={"reason": "engine_without_plan"},
            )
        if checkpoint.build_plan_digest != self._plan.build_plan_digest:
            raise ArtifactIntegrityError(
                f"the checkpoint was taken from BuildPlan {checkpoint.build_plan_digest}, not from"
                f" {self._plan.build_plan_digest}",
                details={
                    "reason": "checkpoint_plan_mismatch",
                    "checkpoint_build_plan_digest": checkpoint.build_plan_digest,
                    "build_plan_digest": self._plan.build_plan_digest,
                },
            )
        if checkpoint.base_seed != self._seed:
            raise ArtifactIntegrityError(
                f"the checkpoint was taken from a run seeded with {checkpoint.base_seed}, not with"
                f" {self._seed}",
                details={
                    "reason": "checkpoint_seed_mismatch",
                    "checkpoint_base_seed": checkpoint.base_seed,
                    "base_seed": self._seed,
                },
            )
        period = measurement_period(checkpoint.state)
        if period != self._measurement_interval_s:
            raise ArtifactIntegrityError(
                "the checkpoint was taken from an engine that measured neighbours every"
                f" {period!r} s, and this one measures every {self._measurement_interval_s!r} s:"
                " resume it with the same period",
                details={
                    "reason": "checkpoint_measurement_period_mismatch",
                    "checkpoint_measurement_interval_s": period,
                    "measurement_interval_s": self._measurement_interval_s,
                },
            )
        world = self._build_world()
        try:
            import_state(world, checkpoint.state, sim_time_s=checkpoint.sim_time_s)
        except WsimError:
            raise  # the engine said what is wrong with the state, as a typed refusal
        except (
            AssertionError,
            StopIteration,
            OverflowError,
            RecursionError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            AttributeError,
        ) as error:
            # Nothing of the state should reach this; should any, it is the checkpoint that is
            # wrong, and it is refused like any other unsound one rather than failing the run.
            raise SchemaValidationError(
                f"the state of the checkpoint does not fit this engine: {type(error).__name__}:"
                f" {error}",
                details={"reason": "checkpoint_state_unreadable", "format": STATE_FORMAT},
            ) from error
        return world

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
        trajectory_stores: dict[str, TrajectoryTraceStore] = {}
        ephemeris_stores: dict[str, EphemerisTraceStore] = {}
        for asset in build_plan.resolved_assets:
            if asset.kind not in (DataAssetKind.TRAJECTORY_ATTITUDE, DataAssetKind.EPHEMERIS):
                continue
            asset_path = self._asset_paths.get((asset.asset_id, asset.version))
            if asset_path is None:
                local = _absolute_local_path(asset.uri)
                if local is not None and local.is_file():
                    actual = sha256_of_file(local)
                    if actual != asset.sha256:
                        raise ArtifactIntegrityError(
                            f"asset ({asset.asset_id}, {asset.version}) sha256 mismatch:"
                            f" expected {asset.sha256}, found {actual}",
                            details={"asset_id": asset.asset_id, "version": asset.version},
                        )
                    asset_path = local
            if asset_path is None:
                continue
            if asset.kind is DataAssetKind.TRAJECTORY_ATTITUDE:
                trajectory_stores[asset.asset_id] = TrajectoryTraceStore.from_parquet(asset_path)
            elif asset.kind is DataAssetKind.EPHEMERIS:
                ephemeris_stores[asset.asset_id] = EphemerisTraceStore.from_parquet(asset_path)
        return LoadedIrs(
            antenna_grids=grids,
            per_tables=tables,
            trace_stores=tuple(stores),
            events=tuple(events),
            trajectory_stores=trajectory_stores,
            ephemeris_stores=ephemeris_stores,
        )
