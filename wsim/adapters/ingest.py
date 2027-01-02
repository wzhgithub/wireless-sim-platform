"""Seam S3: turn a raw export into a registered, immutable ``Collected Data Asset``.

``ingest_asset`` is the one entry point the CLI, gateway, and tests use to bring
real-world data into the platform. It chains the two halves of ingestion so that a raw
file can never become a half-registered asset:

1. the ``DataAdapterPlugin`` converts the raw export into a canonical Parquet table in
   a private staging directory,
2. the bytes the adapter produced are hashed and compared with the ``sha256`` the
   adapter reported, then written into the content-addressed object store, and
3. the ``CollectedDataAsset`` record, now pointing at its store address, is registered.

If any step fails nothing is registered. Re-ingesting identical raw data is an
idempotent no-op, because the canonical bytes (and so their digest) are the same.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from wsim.adapters.archive_curve import ArchiveCurveAdapter
from wsim.adapters.ephemeris import TleEphemerisAdapter
from wsim.adapters.interference_psd import InterferencePsdAdapter
from wsim.adapters.link_trace import LinkLossOrSnrAdapter
from wsim.adapters.per_bler import PerBlerTableAdapter
from wsim.adapters.raw import local_path
from wsim.adapters.trajectory import TrajectoryAttitudeAdapter
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    SchemaValidationError,
    WsimError,
    sha256_bytes,
)
from wsim.contracts.protocols import ArtifactStore, DataAdapterPlugin

#: Object-store category that holds every canonical ``Collected Data Asset`` file.
ASSET_CATEGORY = "assets"

#: The canonical registry of built-in data adapters for every ``DataAssetKind``.
ADAPTERS_BY_KIND: dict[DataAssetKind, type[DataAdapterPlugin]] = {
    DataAssetKind.TRAJECTORY_ATTITUDE: TrajectoryAttitudeAdapter,
    DataAssetKind.LINK_LOSS_OR_SNR: LinkLossOrSnrAdapter,
    DataAssetKind.INTERFERENCE_PSD: InterferencePsdAdapter,
    DataAssetKind.PER_BLER_TABLE: PerBlerTableAdapter,
    DataAssetKind.EPHEMERIS: TleEphemerisAdapter,
    DataAssetKind.ARCHIVE_CURVE: ArchiveCurveAdapter,
}


def adapter_for(kind: DataAssetKind | str) -> DataAdapterPlugin:
    """A new adapter that ingests a raw export of ``kind``.

    ``kind`` is a ``DataAssetKind`` or the name of one, as an upload's ``adapter`` field names
    it. A kind the platform has no adapter for is a :class:`SchemaValidationError`.
    """
    try:
        asset_kind = kind if isinstance(kind, DataAssetKind) else DataAssetKind(kind)
    except ValueError as exc:
        raise SchemaValidationError(
            f"{kind!r} is not a kind of Collected Data Asset; the platform knows"
            f" {', '.join(member.value for member in DataAssetKind)}",
            details={"kind": str(kind), "reason": "unknown_asset_kind"},
        ) from exc
    adapter = ADAPTERS_BY_KIND.get(asset_kind)
    if adapter is None:
        raise SchemaValidationError(
            f"no adapter ingests a raw export of kind {asset_kind.value!r}",
            details={"kind": asset_kind.value, "reason": "no_adapter_for_kind"},
        )
    return adapter()


def ingest_asset(
    adapter: DataAdapterPlugin,
    raw_uri: str,
    asset_id: str,
    version: str,
    binding: BindingMap,
    policy: DataAlignmentPolicy,
    store: ArtifactStore,
) -> CollectedDataAsset:
    """Convert ``raw_uri`` with ``adapter`` and register the result in ``store``.

    The returned record (and the registered one) addresses the asset inside the store.
    Raises the adapter's validation errors (for example :class:`DataGapError`) or
    :class:`ArtifactIntegrityError` when the adapter misreports the digest of the bytes
    it produced, or when the same ``(asset_id, version)`` is already registered with
    different content.
    """
    with tempfile.TemporaryDirectory(prefix="wsim-ingest-") as staging:
        staged = adapter.convert(raw_uri, asset_id, version, binding, policy, Path(staging))
        produced = local_path(staged.uri)
        if not produced.is_file():
            raise WsimError(
                f"adapter {type(adapter).__name__} reported asset bytes at {staged.uri!r},"
                " but nothing was written there",
                details={"uri": staged.uri, "asset_id": asset_id, "version": version},
            )
        data = produced.read_bytes()

    actual = sha256_bytes(data)
    if actual != staged.sha256:
        raise ArtifactIntegrityError(
            f"adapter {type(adapter).__name__} reported sha256 {staged.sha256} for asset"
            f" ({asset_id}, {version}) but produced bytes with sha256 {actual}",
            details={
                "asset_id": asset_id,
                "version": version,
                "reported_sha256": staged.sha256,
                "actual_sha256": actual,
                "reason": "adapter_digest_mismatch",
            },
        )
    uri, digest = store.put_bytes(ASSET_CATEGORY, data, ".parquet")
    asset = staged.model_copy(update={"uri": uri, "sha256": digest})
    store.register_asset(asset)
    return asset
