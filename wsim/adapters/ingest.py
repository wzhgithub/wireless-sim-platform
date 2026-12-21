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

from wsim.adapters.raw import local_path
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    WsimError,
    sha256_bytes,
)
from wsim.contracts.protocols import ArtifactStore, DataAdapterPlugin

#: Object-store category that holds every canonical ``Collected Data Asset`` file.
ASSET_CATEGORY = "assets"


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
