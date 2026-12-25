"""The open registry of algorithms that are benchmarked against one another.

The comparison page of the Digital Twin offers every algorithm the platform knows, draws a control
for each of an algorithm's parameters, runs it and sets its result beside the others. What makes
the page *open* is that it asks nothing of an algorithm beyond the frozen seam of
``wsim.contracts.protocols.AlgorithmBenchmarkPlugin``: a Python object with ``run_benchmark``, and a
``PluginManifest`` of kind ``ALGORITHM_BENCHMARK`` whose ``config_schema`` describes its parameters.

:class:`AlgorithmRegistry` holds them. The three built-in benchmarks — VI-RT, MC-FM and RA-CTC, the
reference implementations in ``plugins_examples.twin_algorithms`` — are in it from the start.
Another is added with :meth:`AlgorithmRegistry.register`, and from that moment it is listed with
the others and can be run with the same request: nothing in the console or the gateway names an
algorithm by hand.

An algorithm is run only through the registry, and the registry does three things for every run: it
checks the parameters against the algorithm's own schema, so that a parameter the algorithm does
not know is refused rather than silently ignored; it gives the algorithm a random stream seeded by
the request, so that the same request gives the same result; and it refuses an algorithm it does
not know by name.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from plugins_examples.twin_algorithms import (
    BENCHMARKS,
    MC_FM,
    RA_CTC,
    VI_RT,
    BenchmarkData,
    BenchRun,
    McFmBenchmark,
    RaCtcBenchmark,
    VirtRtBenchmark,
)
from wsim.compiler import validate_against_schema
from wsim.contracts import (
    PacketEventRecord,
    PluginManifest,
    ResourceNotFoundError,
    RunManifest,
    sha256_bytes,
)
from wsim.contracts.errors import EngineExecutionError, WsimError
from wsim.contracts.protocols import AlgorithmBenchmarkPlugin
from wsim.contracts.twin import (
    AlgorithmBenchmarkInput,
    AlgorithmBenchmarkResult,
    AlgorithmSummary,
)
from wsim.runtime.trace import PACKET_TRACE_CATEGORY, read_packet_trace_parquet, trace_uri
from wsim.scheduler.plugins import PluginCatalog
from wsim.store.rng import SeededRng
from wsim.twin.replay import RunTraces, read_run_traces  # noqa: F401  (re-exported for plugins)

__all__ = [
    "BUILTIN_ALGORITHM_IDS",
    "AlgorithmRegistry",
    "StoreBenchmarkData",
    "RegisteredAlgorithm",
]


class BenchmarkSource(Protocol):
    """What the benchmarks' door to the store needs of the store itself."""

    def get_run_manifest(self, run_id: str) -> RunManifest: ...

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path: ...

    def get_asset_record(self, asset_id: str, version: str) -> Any: ...

    def list_assets(self) -> list[Any]: ...


class BenchmarkViewer(Protocol):
    """Who is asking for a benchmark to run, when the answer may depend on it.

    A ``UserRecord`` of the identity store is one.
    """

    @property
    def user_id(self) -> str: ...

    @property
    def is_admin(self) -> bool: ...


class StoreBenchmarkData:
    """The store as a benchmark's :class:`~plugins_examples.twin_algorithms.BenchmarkData`.

    A benchmark reads what it is told to: the run, the venue or the archived curve an input
    names. Who is asking is bound for the length of one request with :meth:`reading_as`;
    while it is, an asset that is not theirs is not found, exactly as one that does not exist.
    """

    def __init__(self, store: BenchmarkSource, twin_store: Any = None) -> None:
        """
        ``store`` is the authoritative store; ``twin_store`` is where a venue's obstacles are read
        from when the host has the twin tables open, as the gateway does.
        """
        self._store = store
        self._twin_store = twin_store
        self._viewer: ContextVar[BenchmarkViewer | None] = ContextVar(
            "benchmark_viewer", default=None
        )

    @contextmanager
    def reading_as(self, viewer: BenchmarkViewer) -> Iterator[None]:
        """Run the block with ``viewer`` as the one asking: what is not theirs is not found.

        Each thread of the gateway has its own asking user, since two requests may run at once.
        """
        token = self._viewer.set(viewer)
        try:
            yield
        finally:
            self._viewer.reset(token)

    def run(self, run_id: str) -> BenchRun | None:
        """A finished run's manifest and its packet records, read through the store's own door."""
        try:
            manifest: RunManifest = self._store.get_run_manifest(run_id)
        except ResourceNotFoundError:
            return None
        checksums = manifest.artifact_checksums
        if PACKET_TRACE_CATEGORY not in checksums:
            return BenchRun(manifest=manifest, records=())
        sha256 = checksums[PACKET_TRACE_CATEGORY]
        records: tuple[PacketEventRecord, ...] = read_packet_trace_parquet(
            self._store.verify_file_sha256(trace_uri(PACKET_TRACE_CATEGORY, sha256), sha256)
        )
        return BenchRun(manifest=manifest, records=records)

    def venue_obstacles(self, venue_id: str) -> tuple[Any, ...]:
        """The obstacles of a venue's newest stored version."""
        if self._twin_store is None or not venue_id:
            return ()
        versions = self._twin_store.list_venues(venue_id=venue_id)
        if not versions:
            return ()
        newest = max(versions, key=lambda version: version.created_at)
        return tuple(self._twin_store.get_venue(venue_id, newest.version).obstacles)

    def archive(self, dataset_uri: str, dataset_sha256: str | None) -> Any:
        """The curves of an archived curve asset.

        ``dataset_uri`` names the asset by its digest, as ``<asset_id>@<version>``, or by its
        address in the store. The file is checked against ``dataset_sha256`` when one is given, and
        always against the digest the asset was registered with.
        """
        from wsim.adapters.archive_curve import read_archive_curve_parquet

        record = self._asset_named(dataset_uri, dataset_sha256)
        path = self._store.verify_file_sha256(record.uri, record.sha256)
        return read_archive_curve_parquet(path)

    def _asset_named(self, dataset_uri: str, dataset_sha256: str | None) -> Any:
        """The registered asset a dataset name stands for (404 when there is none of that name)."""
        if "@" in dataset_uri:
            asset_id, _, version = dataset_uri.partition("@")
            try:
                record = self._store.get_asset_record(asset_id, version)
            except ResourceNotFoundError:
                record = None
        else:
            digest = dataset_sha256 or dataset_uri
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise WsimError(
                    f"a dataset is named by the digest of an archived curve asset, or as"
                    f" '<asset_id>@<version>', not {dataset_uri!r}",
                    details={"dataset_uri": dataset_uri, "reason": "unknown_dataset"},
                )
            record = next(
                (item for item in self._store.list_assets() if item.sha256 == digest), None
            )
        if record is None:
            raise ResourceNotFoundError(
                f"no archived curve asset is named {dataset_uri!r}",
                details={"dataset_uri": dataset_uri, "reason": "unknown_dataset"},
            )
        # An asset belongs to one user or to the platform, which is the administrators'. For
        # anyone else it is not found, in the same words as an asset that does not exist.
        viewer = self._viewer.get()
        if viewer is not None and not (viewer.is_admin or record.owner_user_id == viewer.user_id):
            raise ResourceNotFoundError(
                f"no archived curve asset is named {dataset_uri!r}",
                details={"dataset_uri": dataset_uri, "reason": "unknown_dataset"},
            )
        if dataset_sha256 is not None and record.sha256 != dataset_sha256:
            raise WsimError(
                "the archived curve asset named does not have the digest the request gives",
                details={
                    "dataset_uri": dataset_uri,
                    "sha256": dataset_sha256,
                    "reason": "digest_mismatch",
                },
            )
        return record


@dataclass(frozen=True)
class RegisteredAlgorithm:
    """An algorithm the registry holds: its manifest, and the plugin behind it."""

    manifest: PluginManifest
    plugin: AlgorithmBenchmarkPlugin


def _builtin(data: BenchmarkData) -> dict[str, RegisteredAlgorithm]:
    return {
        VI_RT: RegisteredAlgorithm(BENCHMARKS[VI_RT][0](), VirtRtBenchmark(data)),
        MC_FM: RegisteredAlgorithm(BENCHMARKS[MC_FM][0](), McFmBenchmark(data)),
        RA_CTC: RegisteredAlgorithm(BENCHMARKS[RA_CTC][0](), RaCtcBenchmark(data)),
    }


#: The algorithms the platform ships, in the order the comparison page shows them.
BUILTIN_ALGORITHM_IDS: tuple[str, ...] = (VI_RT, MC_FM, RA_CTC)


class AlgorithmRegistry:
    """Every algorithm the platform can benchmark, built-in or registered while it runs."""

    def __init__(self, data: BenchmarkData | None = None) -> None:
        """
        ``data`` is how the built-in benchmarks read the store; one that reads nothing is made
        when none is given, and the built-ins then run on their own modelled scenes.
        """
        self._lock = __import__("threading").Lock()
        source = data if data is not None else StoreBenchmarkData(_EmptyStore())
        self._algorithms: dict[str, RegisteredAlgorithm] = _builtin(source)

    def register(
        self, manifest: PluginManifest, plugin: AlgorithmBenchmarkPlugin
    ) -> AlgorithmSummary:
        """Add an algorithm to the registry; from now on it is listed and can be run.

        ``manifest`` must be of kind ``ALGORITHM_BENCHMARK``, and its ``config_schema`` must say
        what the algorithm's parameters are: the page draws its controls from it, and the registry
        refuses a parameter it does not name. An algorithm already registered under the same id
        and version is replaced, and is refused — with a conflict — when its manifest differs.
        """
        from wsim.contracts import ArtifactIntegrityError, PluginKind

        if manifest.kind is not PluginKind.ALGORITHM_BENCHMARK:
            raise WsimError(
                f"an algorithm is registered under a manifest of kind ALGORITHM_BENCHMARK, not"
                f" {manifest.kind.value!r}",
                details={"plugin_id": manifest.plugin_id, "reason": "not_an_algorithm_manifest"},
            )
        if not callable(getattr(plugin, "run_benchmark", None)):
            raise WsimError(
                "an algorithm implements run_benchmark(inputs, params, rng)",
                details={"plugin_id": manifest.plugin_id, "reason": "not_an_algorithm_plugin"},
            )
        with self._lock:
            existing = self._algorithms.get(manifest.plugin_id)
            if existing is not None and existing.manifest != manifest:
                raise ArtifactIntegrityError(
                    f"algorithm {manifest.plugin_id!r} is registered with another manifest; one"
                    " algorithm id means one manifest",
                    details={
                        "plugin_id": manifest.plugin_id,
                        "reason": "algorithm_manifest_conflict",
                    },
                )
            self._algorithms[manifest.plugin_id] = RegisteredAlgorithm(manifest, plugin)
        return self._summary(manifest, plugin)

    def summaries(self) -> list[AlgorithmSummary]:
        """Every registered algorithm, by id, with the schema of its parameters."""
        with self._lock:
            held = list(self._algorithms.values())
        return [
            self._summary(item.manifest, item.plugin)
            for item in sorted(held, key=lambda item: item.manifest.plugin_id)
        ]

    def get(self, algorithm_id: str) -> RegisteredAlgorithm:
        """The algorithm ``algorithm_id`` names; one the registry does not know is not found."""
        try:
            return self._algorithms[algorithm_id]
        except KeyError:
            known = ", ".join(sorted(self._algorithms))
            raise ResourceNotFoundError(
                f"no algorithm is registered as {algorithm_id!r}; the platform benchmarks {known}",
                details={"algorithm_id": algorithm_id, "known": sorted(self._algorithms)},
            ) from None

    def run(
        self,
        algorithm_id: str,
        inputs: AlgorithmBenchmarkInput | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> AlgorithmBenchmarkResult:
        """Run one algorithm on ``inputs`` with ``params``; the result is the algorithm's own.

        The parameters are checked against the algorithm's schema first. The random stream is
        seeded by the input's seed and the algorithm's id, so that the same request gives the same
        result — on every host, and for a custom algorithm as for a built-in one.
        """
        given = inputs if inputs is not None else AlgorithmBenchmarkInput()
        values = dict(params or {})
        algorithm = self.get(algorithm_id)
        validate_against_schema(
            values,
            algorithm.manifest.config_schema,
            subject=f"the parameters of algorithm {algorithm_id!r}",
            context={"algorithm_id": algorithm_id},
        )
        rng = SeededRng(given.seed, f"benchmark:{algorithm_id}")
        try:
            result = algorithm.plugin.run_benchmark(given, values, rng)
        except WsimError:
            raise
        except Exception as error:  # an algorithm that fails says so through a typed error
            raise EngineExecutionError(
                f"algorithm {algorithm_id!r} failed: {type(error).__name__}: {error}",
                details={"algorithm_id": algorithm_id, "reason": "algorithm_failed"},
            ) from error
        if result.algorithm_id != algorithm_id:
            raise EngineExecutionError(
                f"algorithm {algorithm_id!r} answered as {result.algorithm_id!r}",
                details={"algorithm_id": algorithm_id, "answered_as": result.algorithm_id},
            )
        return result

    def compare(
        self,
        algorithm_ids: Sequence[str],
        inputs: AlgorithmBenchmarkInput | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> list[AlgorithmBenchmarkResult]:
        """Several algorithms on one input, in the order they were named, to read side by side.

        An algorithm that fails does not stop the others: its place in the list is held by a
        result whose pipeline records the failure.
        """
        results: list[AlgorithmBenchmarkResult] = []
        for algorithm_id in algorithm_ids:
            try:
                results.append(self.run(algorithm_id, inputs, params))
            except EngineExecutionError as error:
                results.append(self._failed(algorithm_id, inputs, params, error))
        return results

    def _failed(
        self,
        algorithm_id: str,
        inputs: AlgorithmBenchmarkInput | None,
        params: Mapping[str, Any] | None,
        error: WsimError,
    ) -> AlgorithmBenchmarkResult:
        from plugins_examples.twin_algorithms import PLUGIN_VERSION
        from wsim.contracts.twin import AlgorithmPipelineStep

        return AlgorithmBenchmarkResult(
            algorithm_id=algorithm_id,
            algorithm_version=PLUGIN_VERSION,
            provenance="failed",
            params=dict(params or {}),
            input=inputs if inputs is not None else AlgorithmBenchmarkInput(),
            pipeline=(
                AlgorithmPipelineStep(
                    step_id="failed",
                    index=0,
                    label=str(error.message),
                    status="failed",
                    input_sha256=sha256_bytes(b""),
                    output_sha256=sha256_bytes(b""),
                    elapsed_ms=0.0,
                ),
            ),
        )

    def plugin_catalog(self, catalog: PluginCatalog) -> PluginCatalog:
        """``catalog`` with every registered algorithm's manifest and plugin added."""
        from dataclasses import replace

        with self._lock:
            held = dict(self._algorithms)
        return replace(
            catalog,
            manifests={
                **catalog.manifests,
                **{
                    (item.manifest.plugin_id, item.manifest.version): item.manifest
                    for item in held.values()
                },
            },
            algorithm_plugins={
                **getattr(catalog, "algorithm_plugins", {}),
                **{
                    (item.manifest.plugin_id, item.manifest.version): item.plugin
                    for item in held.values()
                },
            },
        )

    @staticmethod
    def _summary(manifest: PluginManifest, plugin: AlgorithmBenchmarkPlugin) -> AlgorithmSummary:
        names = getattr(plugin, "metric_names", ())
        return AlgorithmSummary(
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            algorithm_id=manifest.plugin_id,
            name=getattr(plugin, "name", manifest.plugin_id),
            provenance=str(manifest.config_schema.get("x-provenance", "registered")),
            param_schema={
                key: value for key, value in manifest.config_schema.items() if key != "description"
            },
            metric_names=tuple(str(name) for name in names),
        )


class _EmptyStore:
    """A store that holds nothing, for a registry that reads none."""

    def get_run_manifest(self, run_id: str) -> RunManifest:
        raise ResourceNotFoundError(f"run {run_id!r} is not registered", details={"run_id": run_id})

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path:
        raise ResourceNotFoundError(f"no file at {uri!r}", details={"uri": uri})

    def get_asset_record(self, asset_id: str, version: str) -> Any:
        raise ResourceNotFoundError(f"asset {asset_id!r} is not registered", details={})

    def list_assets(self) -> list[Any]:
        return []
