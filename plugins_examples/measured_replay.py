"""``MaterializedPlugin`` example: a registered ``Collected Data Asset`` replayed as IR.

``wsim ingest`` turns a raw field export into a canonical ``Collected Data Asset``, and a
``ScenarioSpec`` may bind it to ``Radio Interface``s whose ``ChannelAuthorityMode`` is
``measured_loss_trace`` or ``measured_sinr_trace`` — but the ``Simulation Engine`` reads channel
traces only from the ``BuildPlan``'s ``materialized_irs``, and those exist only after a
``Materialized Plugin`` produced them. This plugin is that missing piece: it writes the bound
asset out as the canonical ``Materialized IR`` of the requested kind, so a scenario compiled from
documents alone — an ingested trace, a ``data_bindings`` entry, one ``plugin_bindings`` line —
runs under a measured channel authority.

There is nothing to compute. The adapter already wrote the asset in the canonical layout of its
kind (a ``LINK_LOSS_OR_SNR`` asset uses the ``CHANNEL_TRACE_TENSOR`` layout, a ``PER_BLER_TABLE``
asset the ``PER_LOOKUP_TABLE`` one); ``materialize`` casts each column into the canonical Arrow
schema of the requested ``ir_kind`` and null-fills the columns the asset does not carry. Nothing
random is drawn: the same asset under two materialization seeds yields byte-identical IR.

Where the store comes from
--------------------------
The plugin reads the asset's bytes through the authoritative store's public seam —
``ArtifactStore.verify_file_sha256(asset.uri, asset.sha256)`` — so a file damaged after ingestion
is refused at the read instead of being replayed. But a registry is built before any store exists
(``wsim.scheduler.official_plugins()`` has no store to name), and the frozen plugin contract gives
``materialize`` no store either. The store therefore arrives through a small optional hook:
``MaterializationRunner`` calls ``bind_store(store)`` on a plugin that offers it, right before
``materialize`` — and never on a cache hit, where the plugin does not run at all. The binding is
kept per thread and covers exactly the call that follows it: one instance serves every run of a
host, and two runs may materialize into two stores at the same time.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from wsim.contracts import (
    CollectedDataAsset,
    DeterministicRng,
    MaterializedIrKind,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    SemanticValidationError,
    sha256_canonical,
)
from wsim.contracts.protocols import ArtifactStore
from wsim.materializer import IR_SCHEMA_VERSION, write_ir_parquet
from wsim.materializer.ir_formats import ir_arrow_schema

#: ``plugin_id`` of the example, for the manifest and the plugin registry.
MEASURED_REPLAY = "plugins_examples.measured_replay"

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["asset_id"],
    "properties": {
        "asset_id": {
            "type": "string",
            "minLength": 1,
            "description": "A Collected Data Asset bound by the scenario (data_bindings); its"
            " digest enters the cache key, so a re-ingested trace is materialized anew.",
        },
        "ir_kind": {
            "enum": [kind.value for kind in MaterializedIrKind],
            "description": "The Materialized IR kind to write the asset out as; the default"
            " channel_trace_tensor is what a measured_loss_trace or measured_sinr_trace Radio"
            " Interface reads.",
        },
    },
}


class MeasuredReplayPlugin:
    """``materialize(params, upstream_assets, rng, out_dir) -> (kind, path, schema version)``."""

    def __init__(self) -> None:
        # Kept per thread and cleared by the call it was bound for: one instance serves every run
        # of a host, so a store bound on one thread is never read on another, or later.
        self._bound = threading.local()

    def bind_store(self, store: ArtifactStore) -> None:
        """Receive the authoritative store of the ``MaterializationRunner`` calling next.

        See the module docstring: the runner calls this right before ``materialize``, never on
        a cache hit, and the plugin reads every upstream asset through the store's seam.
        """
        self._bound.store = store

    def __getstate__(self) -> dict[str, Any]:
        """A pickled copy — the registry is pickled to every process worker — carries no store: the
        worker's own runner binds the copy."""
        return {}

    def __setstate__(self, state: dict[str, Any]) -> None:
        del state  # nothing travels: the copy starts unbound
        self._bound = threading.local()

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        del rng  # measured data is replayed, never drawn
        kind = self._requested_kind(params)
        asset = self._bound_asset(params, upstream_assets)
        store = getattr(self._bound, "store", None)
        self._bound.store = None  # the binding covers this call alone
        if store is None:
            raise SemanticValidationError(
                "the measured-replay plugin reads its asset through the authoritative store,"
                " but none was bound; materialize it through a MaterializationRunner, which"
                " calls bind_store(store) before the plugin runs",
                details={"reason": "store_not_bound", "asset_id": asset.asset_id},
            )
        source = pq.read_table(store.verify_file_sha256(asset.uri, asset.sha256))
        schema = ir_arrow_schema(kind)
        columns = {
            name: (
                source.column(name).cast(schema.field(name).type)
                if name in source.column_names
                else pa.nulls(source.num_rows, type=schema.field(name).type)
            )
            for name in schema.names
        }
        path = out_dir / "replayed.parquet"
        write_ir_parquet(kind, pa.table(columns, schema=schema), path)
        return kind, path, IR_SCHEMA_VERSION

    # -- internals ------------------------------------------------------------------

    @staticmethod
    def _requested_kind(params: dict[str, Any]) -> MaterializedIrKind:
        """The ``ir_kind`` the params name, ``channel_trace_tensor`` when they name none."""
        requested = params.get("ir_kind", MaterializedIrKind.CHANNEL_TRACE_TENSOR)
        try:
            return MaterializedIrKind(requested)
        except ValueError as error:
            raise SchemaValidationError(
                f"params name an unknown ir_kind {requested!r}; the canonical kinds are"
                f" {[kind.value for kind in MaterializedIrKind]}",
                details={"reason": "unknown_ir_kind", "ir_kind": str(requested)},
            ) from error

    @staticmethod
    def _bound_asset(
        params: dict[str, Any], upstream_assets: dict[str, CollectedDataAsset]
    ) -> CollectedDataAsset:
        """The bound asset ``params`` name by ``asset_id`` — a plugin receives only those."""
        asset_id = params.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id:
            raise SchemaValidationError(
                "params must name the Collected Data Asset to replay in 'asset_id'",
                details={"reason": "asset_id_missing"},
            )
        asset = upstream_assets.get(asset_id)
        if asset is None:
            raise SemanticValidationError(
                f"asset '{asset_id}' is not bound by the scenario; a Materialized Plugin"
                " receives exactly the bound assets its parameters name",
                details={"reason": "asset_not_bound", "asset_id": asset_id},
            )
        return asset


def measured_replay_manifest(
    produces_ir_kind: MaterializedIrKind | None = MaterializedIrKind.CHANNEL_TRACE_TENSOR,
) -> PluginManifest:
    """The ``PluginManifest`` under which the plugin is registered and locked into a BuildPlan.

    The default manifest declares the ``CHANNEL_TRACE_TENSOR`` kind the plugin exists for, so the
    runner refuses an invocation that reported anything else. A host replaying an asset as another
    ``Materialized IR`` kind (a ``PER_LOOKUP_TABLE``, say) registers a manifest built with that
    kind — or with ``None`` to accept whatever the plugin reports, as the golden suite's
    test-only replay manifest does.
    """
    from plugins_examples import PLUGIN_VERSION  # after the package has finished initializing

    return PluginManifest(
        plugin_id=MEASURED_REPLAY,
        version=PLUGIN_VERSION,
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="plugins_examples.measured_replay:MeasuredReplayPlugin",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical({"requirements": ["pyarrow>=18.0"]}),
        produces_ir_kind=produces_ir_kind,
    )


__all__ = [
    "CONFIG_SCHEMA",
    "MEASURED_REPLAY",
    "MeasuredReplayPlugin",
    "measured_replay_manifest",
]
