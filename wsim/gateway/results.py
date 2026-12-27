"""The console's result data and downloads for one run: pages, charts, and the raw files.

Every function here serves a run the caller has already established the asking user may read —
the routes answer another user's run with the 404 of an unknown one before anything is read.

The traces are read through :mod:`wsim.runtime.trace`'s canonical readers, and every file is
handed out only after the store has verified its bytes against the checksum the run's
:class:`~wsim.contracts.RunManifest` records (:meth:`SqliteArtifactStore.verify_file_sha256`),
so a damaged or tampered file is refused with the store's
:class:`~wsim.contracts.ArtifactIntegrityError` (409) — never served.

What a download answers: the file's own bytes, the checksum as a strong ``ETag``, and a
``Content-Disposition`` name a browser saves. The archive is one zip of the run's files,
written member by member into a temporary directory and streamed from there rather than held
whole in memory; its ``ETag`` identifies the members' content — the zip's own bytes are
reproducible (every member is written with a fixed timestamp) but carry no content beyond the
members the manifest already checksums.

What the host status page can and cannot know, and where each number comes from:

* ``jobs_pending`` / ``jobs_running`` are the authoritative store's own counts of jobs in that
  state, host-wide (:meth:`SqliteArtifactStore.count_jobs`);
* ``max_job_workers`` and ``gpu_worker_slots`` are the gateway's configured concurrency limits;
* ``gpu_slots_in_use`` is the one count the gateway itself keeps: how many of its GPU inference
  slots hold a batch right now, read from the permit semaphore its slot pool lends batches
  through. The platform measures nothing about the accelerator device itself — GPU utilisation,
  memory and temperature are not numbers this page can report.
"""

from __future__ import annotations

import queue
import shutil
import threading
import zipfile
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from wsim.contracts import (
    PacketEventRecord,
    ResourceNotFoundError,
    RunManifest,
)
from wsim.contracts.gateway_api import (
    ControlDecisionEntry,
    ControlDecisionsPage,
    FailureReasonCount,
    PacketTracePage,
    RunChartsResponse,
    SinrSeries,
)
from wsim.contracts.models import ControlReplayEntry, canonical_json_bytes, sha256_bytes
from wsim.contracts.twin import TwinFrozenModel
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
from wsim.store import SqliteArtifactStore

__all__ = [
    "FileDownload",
    "SatelliteCurveSeries",
    "SatelliteCurvesResponse",
    "archive_file",
    "charts",
    "control_decisions_page",
    "packet_trace_page",
    "run_file_download",
    "satellite_curves",
    "trace_download",
]

#: ``event_kind`` of the engine events a run's satellite curves are read from (ADR-0015).
SATELLITE_GEOMETRY_EVENT = "satellite_geometry"

#: The Parquet trace categories a download route names, by the path segment the console uses.
TRACE_ARTIFACTS: dict[str, str] = {
    "packet-trace": PACKET_TRACE_CATEGORY,
    "event-trace": EVENT_TRACE_CATEGORY,
    "control-log": CONTROL_LOG_CATEGORY,
}

#: The browser name of each trace file, and of the two non-Parquet downloads.
_DOWNLOAD_NAMES: dict[str, str] = {
    PACKET_TRACE_CATEGORY: "packet_trace.parquet",
    EVENT_TRACE_CATEGORY: "event_trace.parquet",
    CONTROL_LOG_CATEGORY: "control_log.parquet",
}

#: The zip members of a run's archive, in the order the archive writes them.
_ARCHIVE_MEMBERS: dict[str, str] = {
    PACKET_TRACE_CATEGORY: "packet_trace.parquet",
    EVENT_TRACE_CATEGORY: "event_trace.parquet",
    CONTROL_LOG_CATEGORY: "control_log.parquet",
}

#: ``ZipInfo`` timestamps start at 1980: a fixed date keeps the archive bytes reproducible.
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class FileDownload:
    """One file the gateway hands to a browser: verified, named, and its checksum as its ETag.

    ``path`` names a file of the authoritative store, streamed from disk; ``content`` holds
    bytes in memory (the run manifest is small). Exactly one of the two is set.
    """

    filename: str
    media_type: str
    sha256: str
    path: Path | None = None
    content: bytes | None = None


# ---------------------------------------------------------------------------
# Result data of one run
# ---------------------------------------------------------------------------


def packet_trace_page(
    store: SqliteArtifactStore, manifest: RunManifest, *, limit: int, offset: int
) -> PacketTracePage:
    """One page of the run's packet records, in the canonical order of the trace."""
    records = _packet_records(store, manifest)
    return PacketTracePage(
        run_id=manifest.run_id,
        total=len(records),
        offset=offset,
        limit=limit,
        records=list(records[offset : offset + limit]),
    )


def charts(store: SqliteArtifactStore, manifest: RunManifest) -> RunChartsResponse:
    """What the run's two charts draw, computed on the host from the packet trace.

    ``failure_reasons`` counts every failed hop by its unified failure reason, most frequent
    first. ``sinr_over_time`` holds every hop the trace carries a measured SINR for —
    delivered and lost alike, of every flow the run sent — as ``(time in seconds, effective
    SINR in dB)`` pairs in the order of the simulation. The browser never loads the trace.
    """
    records = _packet_records(store, manifest)
    counts = Counter(
        record.failure_reason.value for record in records if record.failure_reason is not None
    )
    return RunChartsResponse(
        run_id=manifest.run_id,
        failure_reasons=[
            FailureReasonCount(reason=reason, count=count)
            for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        ],
        sinr_over_time=SinrSeries(
            delivered=[
                [record.sim_time_s, record.effective_sinr_db]
                for record in records
                if record.effective_sinr_db is not None and record.delivered_hop
            ],
            lost=[
                [record.sim_time_s, record.effective_sinr_db]
                for record in records
                if record.effective_sinr_db is not None and not record.delivered_hop
            ],
        ),
    )


class SatelliteCurveSeries(TwinFrozenModel):
    """The curves of one pass: what one node on the ground observed of one satellite, against time.

    Each column holds one value per sample, in time order; the samples are those the engine traced
    at every refresh of its coupling. ``carrier_doppler_shift_hz`` is the signed ``Carrier Doppler
    Shift`` for the carrier of the node's Radio Interface on the link (ADR-0015).
    """

    node_id: str
    satellite_node_id: str
    sim_time_s: tuple[float, ...]
    elevation_deg: tuple[float, ...]
    azimuth_deg: tuple[float, ...]
    slant_range_m: tuple[float, ...]
    one_way_delay_s: tuple[float, ...]
    carrier_doppler_shift_hz: tuple[float, ...]
    visible: tuple[bool, ...]


class SatelliteCurvesResponse(TwinFrozenModel):
    """The curves of a run's satellite passes: one series for each pair of a node on the ground and
    a satellite its ``Logical Link`` s reach, and the constellation the run names."""

    run_id: str
    constellation_ref: str | None
    series: tuple[SatelliteCurveSeries, ...]


def satellite_curves(store: SqliteArtifactStore, manifest: RunManifest) -> SatelliteCurvesResponse:
    """The curves of the run's satellite passes, read from its event trace.

    The engine traces what each node on the ground sees of each satellite it is linked to at every
    refresh of the coupling, as ``satellite_geometry`` events; they are grouped by pair here, in
    node and satellite order, each in time order. A run that traced none — a run on the ground —
    is a 404, as a run without a control log is.
    """
    events: tuple[TraceEvent, ...] = read_event_trace_parquet(
        _verified_trace(store, manifest, EVENT_TRACE_CATEGORY)
    )
    traced = [event for event in events if event.event_kind == SATELLITE_GEOMETRY_EVENT]
    if not traced:
        raise ResourceNotFoundError(
            f"run run_id={manifest.run_id!r} traced the geometry of no satellite",
            details={"run_id": manifest.run_id, "reason": "no_satellite_curves"},
        )
    grouped: dict[tuple[str, str], list[TraceEvent]] = {}
    for event in sorted(traced, key=lambda event: (event.sim_time_s, event.target_id)):
        key = (event.target_id.removeprefix("node:"), str(event.payload["satellite_node_id"]))
        grouped.setdefault(key, []).append(event)
    return SatelliteCurvesResponse(
        run_id=manifest.run_id,
        constellation_ref=manifest.constellation_ref,
        series=tuple(
            SatelliteCurveSeries(
                node_id=node_id,
                satellite_node_id=satellite_id,
                sim_time_s=tuple(event.sim_time_s for event in events),
                elevation_deg=tuple(float(event.payload["elevation_deg"]) for event in events),
                azimuth_deg=tuple(float(event.payload["azimuth_deg"]) for event in events),
                slant_range_m=tuple(float(event.payload["slant_range_m"]) for event in events),
                one_way_delay_s=tuple(float(event.payload["one_way_delay_s"]) for event in events),
                carrier_doppler_shift_hz=tuple(
                    float(event.payload["carrier_doppler_shift_hz"]) for event in events
                ),
                visible=tuple(bool(event.payload["visible"]) for event in events),
            )
            for (node_id, satellite_id), events in sorted(grouped.items())
        ),
    )


def control_decisions_page(
    store: SqliteArtifactStore, manifest: RunManifest, *, limit: int, offset: int
) -> ControlDecisionsPage:
    """One page of the run's control decisions, in the order of the control replay log.

    A run without a control loop has no control replay log, and this is a 404 — the run
    exists, but it has no decisions to show.
    """
    entries = _control_entries(store, manifest)
    return ControlDecisionsPage(
        run_id=manifest.run_id,
        total=len(entries),
        offset=offset,
        entries=[_decision_entry(entry) for entry in entries[offset : offset + limit]],
    )


def _decision_entry(entry: ControlReplayEntry) -> ControlDecisionEntry:
    """One control replay entry as the console's decision list reads it."""
    return ControlDecisionEntry(
        sim_time_s=entry.sim_time_s,
        stage_name=entry.stage_name,
        instance_id=entry.instance_id,
        target_ids=list(entry.target_ids),
        actions=list(entry.actions),
        fallback_triggered=entry.fallback_triggered,
        fallback_reason=entry.fallback_reason,
    )


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------


def run_file_download(
    store: SqliteArtifactStore, manifest: RunManifest, artifact: str
) -> FileDownload:
    """One raw file of a run, by the path segment the console asks for.

    ``packet-trace``, ``event-trace`` and ``control-log`` name the run's Parquet traces —
    404 when the run has none of that kind (a run without a control loop, for instance) and
    a 409 when the store's verification finds the bytes damaged. ``run-manifest`` is the
    manifest as canonical JSON — byte for byte what the store holds. ``archive`` is written
    separately, through :func:`archive_file`.
    """
    if artifact == "run-manifest":
        content = canonical_json_bytes(manifest)
        return FileDownload(
            filename=f"{manifest.run_id}_run_manifest.json",
            media_type="application/json",
            sha256=sha256_bytes(content),
            content=content,
        )
    if artifact in TRACE_ARTIFACTS:
        return trace_download(store, manifest, TRACE_ARTIFACTS[artifact])
    raise ResourceNotFoundError(
        f"run run_id={manifest.run_id!r} has no {artifact!r} file",
        details={"run_id": manifest.run_id, "artifact": artifact, "reason": "unknown_artifact"},
    )


def trace_download(
    store: SqliteArtifactStore, manifest: RunManifest, category: str
) -> FileDownload:
    """One Parquet trace of the run: verified against its checksum before it is handed out."""
    path = _verified_trace(store, manifest, category)
    return FileDownload(
        filename=f"{manifest.run_id}_{_DOWNLOAD_NAMES[category]}",
        media_type="application/octet-stream",
        sha256=manifest.artifact_checksums[category],
        path=path,
    )


def archive_file(
    directory: Path, store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[Path, str]:
    """Write the run's four files as one zip under ``directory``; return its path and ETag.

    A trace the run does not have is simply not in the archive; the manifest always is. The
    ETag is a digest of the members' names and checksums: it identifies exactly what the
    archive holds, whatever the compression did with it. The members are verified before the
    first byte is written, so a damaged store refuses the download instead of zipping it.
    The zip itself is streamed member by member onto disk — nothing of it is held in memory
    — and the route streams that file to the browser, cleaning the directory up afterwards.
    """
    members = _archive_members(store, manifest)
    etag = sha256_bytes(canonical_json_bytes({name: checksum for name, _, checksum in members}))
    path = directory / f"{manifest.run_id}_results.zip"
    with path.open("wb") as target:
        for chunk in _zip_chunks(members):
            target.write(chunk)
    return path, etag


def _archive_members(
    store: SqliteArtifactStore, manifest: RunManifest
) -> list[tuple[str, Path | bytes, str]]:
    """The archive's members: the manifest and every trace the run has, each verified."""
    members: list[tuple[str, Path | bytes, str]] = [
        (
            "run_manifest.json",
            canonical_json_bytes(manifest),
            sha256_bytes(canonical_json_bytes(manifest)),
        )
    ]
    for category, member_name in _ARCHIVE_MEMBERS.items():
        if category in manifest.artifact_checksums:
            checksum = manifest.artifact_checksums[category]
            members.append((member_name, _verified_trace(store, manifest, category), checksum))
    return members


def _zip_chunks(members: Sequence[tuple[str, Path | bytes, str]]) -> Iterator[bytes]:
    """Stream the zip a member at a time: a producer zips, the iterator yields what it wrote.

    ``zipfile`` writes sequentially and needs its file object's position intact between
    members, so the writes run on their own thread into an unbounded queue, and the iterator
    yields each chunk the producer appends until the central directory is written.
    """
    chunks: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()

    def produce() -> None:
        try:
            with zipfile.ZipFile(_ChunkSink(chunks), "w", zipfile.ZIP_DEFLATED) as archive:
                for name, source, _checksum in members:
                    info = zipfile.ZipInfo(name, date_time=_ZIP_EPOCH)
                    with archive.open(info, "w") as target:
                        if isinstance(source, Path):
                            with source.open("rb") as handle:
                                shutil.copyfileobj(handle, target)
                        else:
                            target.write(source)
        finally:
            chunks.put(None)

    threading.Thread(target=produce, name="wsim-archive-zip", daemon=True).start()

    def consume() -> Iterator[bytes]:
        while (chunk := chunks.get()) is not None:
            yield chunk

    return consume()


class _ChunkSink:
    """A write-only stream the archive is written through, one queued chunk per write.

    ``zipfile`` treats it as the unseekable stream it is — ``tell`` raises — so every
    member is written with a data descriptor and the central directory streams out at the
    end; nothing of the archive is ever held whole in memory.
    """

    def __init__(self, chunks: queue.SimpleQueue[bytes | None]) -> None:
        self._chunks = chunks

    def writable(self) -> bool:
        return True

    def write(self, data: bytes) -> int:
        self._chunks.put(bytes(data))
        return len(data)

    def flush(self) -> None:
        """Nothing to flush: every write is already handed on to the consumer."""

    def close(self) -> None:
        """Nothing to close: the queue hands the stream out as it is written."""

    def tell(self) -> int:
        raise OSError("the archive streams out while it is written: it has no position")


# ---------------------------------------------------------------------------
# The traces themselves
# ---------------------------------------------------------------------------


def _packet_records(
    store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[PacketEventRecord, ...]:
    """The run's packet records, read from its verified packet trace."""
    return read_packet_trace_parquet(_verified_trace(store, manifest, PACKET_TRACE_CATEGORY))


def _control_entries(
    store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[ControlReplayEntry, ...]:
    """The run's control replay entries, read from its verified control log (404 without one)."""
    if manifest.control_replay_log_uri is None:
        raise _without_artifact(manifest, CONTROL_LOG_CATEGORY)
    return read_control_replay_parquet(_verified_trace(store, manifest, CONTROL_LOG_CATEGORY))


def _verified_trace(store: SqliteArtifactStore, manifest: RunManifest, category: str) -> Path:
    """The local file of one trace category, verified against the manifest (404 without one)."""
    checksum = manifest.artifact_checksums.get(category)
    if checksum is None:
        raise _without_artifact(manifest, category)
    return store.verify_file_sha256(trace_uri(category, checksum), checksum)


def _without_artifact(manifest: RunManifest, category: str) -> ResourceNotFoundError:
    return ResourceNotFoundError(
        f"run run_id={manifest.run_id!r} has no {category} trace",
        details={"run_id": manifest.run_id, "artifact": category, "reason": "artifact_absent"},
    )
