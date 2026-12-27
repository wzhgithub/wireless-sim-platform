"""The console's measured-data routes: upload and ingest, the asset listing, the download.

A user uploads a raw export from the browser and the gateway ingests it — the very same
:func:`wsim.adapters.ingest_asset` the ``wsim ingest`` command runs, with the same data
adapters and the same validation — and the resulting Collected Data Asset belongs to that
user. Only they may list it, download its canonical Parquet file, or bind it to a scenario;
another user is answered with 404, exactly like another user's job, so whose assets exist
is never revealed. An asset ingested from the command line has no owner and belongs to the
administrators.

Routes
------
``POST /api/v1/assets``
    A multipart form: ``file`` (the raw export), ``adapter`` (one of the names
    :data:`wsim.cli.main.BUILTIN_ADAPTERS` knows, or the id of an official plugin's data
    adapter), ``asset_id`` and ``version`` (the immutable identity to register),
    ``binding_map`` (the Binding Map as JSON text), and optionally ``alignment`` (the data
    alignment policy as JSON text; the default policy when absent). Answers 201 with the
    asset's :class:`~wsim.contracts.AssetSummary`.

``GET /api/v1/assets``
    The signed-in user's assets (an administrator's: every asset), as
    :class:`~wsim.contracts.AssetSummary` records.

``GET /api/v1/assets/{asset_id}/versions/{version}/file``
    The asset's canonical Parquet file, its bytes verified against its digest before they
    are served. 404 to anyone but its owner (or an administrator for an unowned asset).

Uploads are refused before anything of them is registered when the export is larger than
the application's ``max_upload_bytes`` (400, ``file_too_large``); the bytes are copied to a
temporary file in chunks, so an upload is never held in memory. A malformed export is the
adapter's own typed error, at the status its class declares. An ingest leaves an audit
record through :func:`wsim.gateway.identity.record_audit`, naming the actor and the asset.
"""

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError

from wsim.adapters import ADAPTERS_BY_KIND, adapter_for
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    ResourceNotFoundError,
    SchemaValidationError,
)
from wsim.contracts.gateway_api import AssetSummary
from wsim.contracts.protocols import DataAdapterPlugin
from wsim.gateway.service import GatewayService
from wsim.scheduler import official_plugins
from wsim.store.identity import AssetRecord, UserRecord

# Deliberately no `from __future__ import annotations` in this module: the routes take
# their user dependency through a closure variable of `assets_router`, and an annotation
# held as a string could not resolve that name — with real annotations, `actor:
# Annotated[UserRecord, Depends(user_dependency)]` is built at definition time, closure
# included. Every type used here exists natively in Python 3.12.

__all__ = ["DEFAULT_MAX_UPLOAD_BYTES", "assets_router"]

#: How many bytes of raw export one upload may carry. A measured campaign's CSV, JSON or
#: Parquet export stays far below this; a browser upload past it is a mistake, and the
#: bound keeps one request from filling the compute host's disk. An application may set a
#: tighter or looser bound with ``create_gateway_app(max_upload_bytes=...)``.
DEFAULT_MAX_UPLOAD_BYTES = 256 * 1024 * 1024

#: How large a chunk of the upload is copied at a time.
_CHUNK_BYTES = 1024 * 1024


def assets_router(
    service: GatewayService,
    *,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    user_dependency: Callable[[Request], UserRecord],
) -> APIRouter:
    """The ``/api/v1`` asset routes over ``service``, refusing uploads past the byte bound.

    ``user_dependency`` is the application's identified-user dependency —
    :func:`wsim.gateway.app._identified_user` — passed in rather than imported, since the
    application defines it and imports this module.
    """
    if max_upload_bytes < 1:
        raise ValueError("max_upload_bytes must be a positive number of bytes")

    router = APIRouter()

    @router.post(
        "/assets",
        response_model=AssetSummary,
        status_code=201,
        summary="Upload a raw export and ingest it as the signed-in user's asset",
    )
    def upload_asset(
        actor: Annotated[UserRecord, Depends(user_dependency)],
        file: UploadFile,
        adapter: Annotated[
            str, Form(description="Data adapter for the raw export, as 'wsim ingest' names one")
        ],
        asset_id: Annotated[str, Form(description="Id of the Collected Data Asset")],
        version: Annotated[
            str, Form(description="Version of the asset (immutable once registered)")
        ],
        binding_map: Annotated[str, Form(description="The Binding Map, as JSON text")],
        alignment: Annotated[
            str | None, Form(description="The data alignment policy, as JSON text (optional)")
        ] = None,
    ) -> AssetSummary:
        """Ingest an uploaded raw export exactly as ``wsim ingest`` would, as ``actor``'s asset."""
        plugin = _adapter(adapter)
        binding = _binding_map(binding_map)
        policy = _alignment(alignment)
        with tempfile.TemporaryDirectory(prefix="wsim-upload-") as staging:
            # Keep the export's own suffix: the adapters tell CSV, JSON and Parquet apart
            # by it, and a file with none of them is the adapter's own typed refusal.
            suffix = Path(file.filename or "raw").suffix
            raw = _stream_to_temporary(file, Path(staging) / f"raw{suffix}", max_upload_bytes)
            record = service.ingest_asset(actor, plugin, raw, asset_id, version, binding, policy)
        return _asset_summary(record)

    @router.get(
        "/assets",
        response_model=list[AssetSummary],
        summary="The signed-in user's assets (an administrator's: every asset)",
    )
    def list_assets(actor: Annotated[UserRecord, Depends(user_dependency)]) -> list[AssetSummary]:
        return [_asset_summary(record) for record in service.list_assets(actor)]

    @router.get(
        "/assets/{asset_id}/versions/{version}/file",
        response_class=FileResponse,
        summary="Download an asset's canonical Parquet file, verified against its digest",
    )
    def download_asset(
        asset_id: str,
        version: str,
        actor: Annotated[UserRecord, Depends(user_dependency)],
    ) -> FileResponse:
        path = service.asset_file(actor, asset_id, version)
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=f"{asset_id}-{version}.parquet",
        )

    return router


# ---------------------------------------------------------------------------
# the pieces of one upload
# ---------------------------------------------------------------------------


def _adapter(name: str) -> DataAdapterPlugin:
    """The data adapter ``name`` names, from the same registry ``wsim ingest`` chooses from.

    The platform's own adapters first (the registry :data:`wsim.cli.main.BUILTIN_ADAPTERS`
    holds), then the adapter of a ``DataAssetKind`` the Digital Twin added, as an archive
    curve, then the official plugins' registered data adapters. An unknown name is a 404
    that lists what the gateway does know.
    """
    # Imported here, not at module level: wsim.cli.main imports wsim.gateway, so importing
    # it while this package is still loading would be a cycle.
    from wsim.cli.main import BUILTIN_ADAPTERS

    built_in = BUILTIN_ADAPTERS.get(name)
    if built_in is not None:
        return built_in()
    if name in {kind.value for kind in ADAPTERS_BY_KIND}:
        return adapter_for(name)
    registered = official_plugins().data_adapters.get(name)
    if registered is None:
        # An adapter can stand in two of the registries, as the ephemeris adapter does: it is
        # named once, where the first registry that holds it comes.
        raise ResourceNotFoundError(
            f"unknown data adapter {name!r}",
            details={
                "adapter": name,
                "known": list(
                    dict.fromkeys(
                        (
                            *BUILTIN_ADAPTERS,
                            *sorted(kind.value for kind in ADAPTERS_BY_KIND),
                            *sorted(official_plugins().data_adapters),
                        )
                    )
                ),
            },
        )
    return registered


def _binding_map(text: str) -> BindingMap:
    """The ``Binding Map`` the ``binding_map`` form field carries as JSON text (400 otherwise)."""
    try:
        return BindingMap.model_validate_json(text)
    except ValidationError as error:
        raise _invalid_field("binding_map", error) from error


def _alignment(text: str | None) -> DataAlignmentPolicy:
    """The alignment policy the ``alignment`` form field carries, or the default policy."""
    if text is None:
        return DataAlignmentPolicy()
    try:
        return DataAlignmentPolicy.model_validate_json(text)
    except ValidationError as error:
        raise _invalid_field("alignment", error) from error


def _invalid_field(field: str, error: ValidationError) -> SchemaValidationError:
    """The refusal for a form field that is not the JSON model the request expects."""
    return SchemaValidationError(
        f"the {field} form field is not valid: {error.errors()[0]['msg']}",
        details={"reason": f"invalid_{field}", "field": field},
    )


def _stream_to_temporary(file: UploadFile, destination: Path, limit: int) -> Path:
    """Copy the uploaded export to ``destination``, refusing one larger than ``limit`` bytes.

    The copy runs in chunks, so an upload is never held in memory: Starlette's multipart
    parser has already spooled the request's parts to a temporary file, and this streams
    from it to the staging file the ingest reads. An export past the bound stops the copy
    at once — nothing of it reaches the store, which is where an ingest would have written
    it whole.
    """
    copied = 0
    with destination.open("wb") as out:
        while chunk := file.file.read(_CHUNK_BYTES):
            copied += len(chunk)
            if copied > limit:
                raise SchemaValidationError(
                    f"the uploaded export is {copied} bytes, past the {limit}-byte limit;"
                    " nothing of it was ingested",
                    details={
                        "reason": "file_too_large",
                        "limit_bytes": limit,
                        "bytes_seen": copied,
                    },
                )
            out.write(chunk)
    return destination


def _asset_summary(record: AssetRecord) -> AssetSummary:
    """One asset record as the console's asset page reads it."""
    return AssetSummary(
        asset_id=record.asset_id,
        version=record.version,
        kind=record.kind,
        sha256=record.sha256,
        owner_user_id=record.owner_user_id,
        created_at=record.created_at,
        has_reference_signal_power_s=record.has_reference_signal_power_s,
        has_noise_plus_interference=record.has_noise_plus_interference,
        has_full_psd=record.has_full_psd,
        usable_as_measured_sinr_trace=usable_as_measured_sinr_trace(record),
    )


def usable_as_measured_sinr_trace(record: AssetRecord) -> bool:
    """Whether the asset carries the fields a measured SINR trace needs.

    A reference signal power throughout, and a noise-plus-interference floor or a full PSD:
    exactly the evidence a ``MEASURED_SINR_TRACE`` Radio Interface requires before a delta
    PSD may be superposed over it.
    """
    return record.has_reference_signal_power_s and (
        record.has_noise_plus_interference or record.has_full_psd
    )
