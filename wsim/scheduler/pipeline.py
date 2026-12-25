"""The job pipeline: the six stages a job passes through, recorded as they really run.

A job submitted to the gateway is admitted, compiled, materialized, run, analysed and archived.
Each is a piece of the platform's real work, and :class:`JobStageRecorder` writes one call record
per stage while that work is done — never on a timer, and never made up afterwards::

    gateway_ingest     the gateway checks the submission and admits the job
    compile_validate   the scenario is resolved and compiled into a ``BuildPlan``
    materialize        the ``Materialized Plugin`` instances compute their ``Materialized IR``
    engine_run         the ``Simulation Engine`` is prepared, advanced and asked for its results
    analyze_verify     the traces are written, read back and compared with what the engine made
    archive            the ``RunManifest`` is written to the store

``materialize`` happens inside ``compile_validate``, so its record lies within that stage's. The
records of one job share its ``job_id``, its ``trace_id`` and, once there is one, its ``run_id``:
the pipeline page finds the whole chain of a job by any of the three.

What a record says of what a stage was given and what it answered is a summary, and a summary is
redacted: the value of a credential is never written to a call record, and nothing is kept beyond
the names, counts and digests the pipeline page shows.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from wsim.contracts import (
    JobStageEvent,
    RunManifest,
    SimulationRunOutput,
    WsimError,
    sha256_bytes,
    sha256_canonical,
)
from wsim.contracts.models import FrozenModel
from wsim.contracts.twin import JobStageName
from wsim.runtime.trace import TraceEvent
from wsim.store.sqlite_store import SqliteArtifactStore

__all__ = [
    "MAX_ITEMS",
    "MAX_TEXT",
    "PIPELINE_STAGES",
    "ExportDocument",
    "JobStageRecorder",
    "RunStages",
    "Analysis",
    "export_stage_events",
    "sanitize_summary",
]

_logger = logging.getLogger(__name__)

#: The six stages of the job pipeline, in the order a job passes through them.
PIPELINE_STAGES: tuple[JobStageName, ...] = (
    "gateway_ingest",
    "compile_validate",
    "materialize",
    "engine_run",
    "analyze_verify",
    "archive",
)

#: Keys whose value is a credential or a secret, however they are spelled: what they hold is
#: never kept.
_SECRET_KEY_PARTS = ("password", "passwd", "passphrase", "secret", "token", "credential")
_SECRET_KEYS = frozenset({"authorization", "cookie", "set_cookie", "api_key", "apikey", "headers"})

#: The most a summary holds of any one text, of a list, or of a mapping: a call record is a
#: summary of a payload and never the payload itself.
MAX_TEXT = 160
MAX_ITEMS = 24
MAX_DEPTH = 4

#: What is written in the place of a credential's value.
REDACTED = "[redacted]"

#: How the job pipeline names what it analyses, when a job asks for more than the traces' check.
Analysis = Callable[[SimulationRunOutput, Sequence[TraceEvent] | None], Mapping[str, Any]]


def _normalized_key(key: str) -> str:
    """``key`` as the secret keys are written: NFKC, narrow letters, underscores, lower case."""
    text = unicodedata.normalize("NFKC", str(key)).strip().casefold()
    return "_".join(text.replace("-", "_").replace(" ", "_").split()).strip("_")


def _is_secret(key: str) -> bool:
    """Whether the value under ``key`` is a credential: a secret in its own right or inside it."""
    normalized = _normalized_key(key)
    if normalized in _SECRET_KEYS:
        return True
    return any(part in normalized for part in _SECRET_KEY_PARTS)


def sanitize_summary(value: Any, *, redact: Sequence[str] = ()) -> Any:
    """What a call record keeps of ``value``: no credential, and nothing beyond a summary.

    The value under a key that names a credential is replaced, wherever in ``value`` it lies. A
    text is cut to :data:`MAX_TEXT` characters, a list to its first :data:`MAX_ITEMS` members and
    a mapping to its first :data:`MAX_ITEMS` keys; what lies deeper than :data:`MAX_DEPTH` is
    written as a count. A number that is not finite is written as text: a record is JSON, and
    JSON has no way to write one.

    ``redact`` names texts that are secrets themselves — the values of a poller's headers, say —
    and each of them is struck out of every text that holds it.
    """
    secrets = tuple(sorted((item for item in redact if item), key=len, reverse=True))
    return _summarize(value, 0, secrets)


def _summarize(value: Any, depth: int, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value
    if isinstance(value, float):
        finite = value == value and value not in (float("inf"), float("-inf"))
        return value if finite else str(value)
    if isinstance(value, str):
        return _text(value, secrets)
    if isinstance(value, FrozenModel):
        return _summarize(value.model_dump(mode="json"), depth, secrets)
    if isinstance(value, Mapping):
        if depth >= MAX_DEPTH:
            return {"count": len(value)}
        kept: dict[str, Any] = {}
        # What is not a secret comes first, so that a long payload loses the tail and not a field
        # a reader needs; a secret's value is never kept, whichever it loses.
        keys = sorted(list(value.keys()), key=lambda key: (_is_secret(str(key)), str(key)))
        for key in keys[:MAX_ITEMS]:
            name = str(key)
            kept[name] = (
                REDACTED if _is_secret(name) else _summarize(value[key], depth + 1, secrets)
            )
        if len(keys) > MAX_ITEMS:
            kept["…"] = {"more": len(keys) - MAX_ITEMS}
        return kept
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth >= MAX_DEPTH:
            return {"count": len(value)}
        members = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else list(value)
        shown = [_summarize(member, depth + 1, secrets) for member in members[:MAX_ITEMS]]
        if len(members) > MAX_ITEMS:
            shown.append({"more": len(members) - MAX_ITEMS})
        return shown
    return _text(repr(value), secrets)


def _text(value: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        value = value.replace(secret, REDACTED)
    return value if len(value) <= MAX_TEXT else value[: MAX_TEXT - 1] + "…"


def _now() -> str:
    """This instant, as UTC ISO-8601 text with microseconds: the form the store keeps."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class RunStages:
    """What the runner tells the recorder while it drives one run.

    The runner calls these at the moments of a run's life; none of them computes anything. An
    instance of this class does nothing, which is what a run recorded by nobody needs.
    """

    def engine_started(self) -> None: ...

    def engine_finished(self) -> None: ...

    def analysis_started(self) -> None: ...

    def analysis_finished(
        self, output: SimulationRunOutput, events: Sequence[TraceEvent] | None
    ) -> None: ...

    def archive_started(self) -> None: ...

    def archive_finished(self, manifest: RunManifest) -> None: ...

    def failed(self, error: BaseException) -> None: ...


class _StageAnswer:
    """What a stage answers, as the code running it reports it before the stage ends."""

    response: dict[str, Any]

    def __init__(self) -> None:
        self.response = {}

    def answer(self, **summary: Any) -> None:
        self.response.update(summary)


class JobStageRecorder(RunStages):
    """Writes the call records of one job's pipeline as its stages run; it is also the
    :class:`RunStages` the runner reports to.

    The gateway makes one for each job it admits and hands it to the code that runs the job. A
    stage is begun with :meth:`begin` and ended with :meth:`end` — for a stage whose parts run in
    different places, as ``compile_validate`` does — or run inside :meth:`stage`, which does both.
    Each stage of a job is one record: it is written when the stage begins, as ``started``, and
    written again when the stage ends, with how it ended.

    The recorder is used by one thread at a time, as the job it records is.
    """

    def __init__(
        self,
        store: SqliteArtifactStore,
        *,
        job_id: str,
        trace_id: str | None = None,
        api_path: str = "",
        analysis: Analysis | None = None,
        redact: Sequence[str] = (),
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        """
        ``trace_id`` ties the job's records together and to whatever else carries it; one is
        made up when none is given. ``analysis`` is run inside ``analyze_verify`` when the job
        asks for more than the traces' check, and what it returns is that stage's answer.
        ``redact`` names secrets that no summary of this job may repeat.
        """
        self._store = store
        self._job_id = job_id
        self._trace_id = trace_id if trace_id is not None else uuid.uuid4().hex
        self._api_path = api_path
        self._analysis = analysis
        self._redact = tuple(redact)
        self._clock = clock
        self._lock = threading.Lock()
        self._open: dict[JobStageName, tuple[JobStageEvent, float]] = {}
        self._records: dict[int, JobStageEvent] = {}
        self.run_id: str | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._job_id!r}, trace_id={self._trace_id!r})"

    @property
    def job_id(self) -> str:
        """The job whose pipeline this records."""
        return self._job_id

    @property
    def trace_id(self) -> str:
        """What ties the records of this job together, and to whatever else carries it."""
        return self._trace_id

    # -- the records ---------------------------------------------------------------

    def begin(self, stage: JobStageName, *, request_summary: Mapping[str, Any]) -> None:
        """Record that ``stage`` has begun, with a redacted summary of what it was given.

        A stage is begun once for a job: a second call, for a stage that is already open, changes
        nothing.
        """
        with self._lock:
            if stage in self._open:
                return
            event = self._write(
                JobStageEvent(
                    event_id=1,  # a new record is given its id by the store
                    job_id=self._job_id,
                    run_id=self.run_id,
                    trace_id=self._trace_id,
                    stage=stage,
                    status="started",
                    api_path=self._api_path,
                    started_at=_now(),
                    request_summary=sanitize_summary(request_summary, redact=self._redact),
                ),
                append=True,
            )
            self._open[stage] = (event, self._clock())

    def end(
        self,
        stage: JobStageName,
        *,
        response_summary: Mapping[str, Any] | None = None,
        error: BaseException | None = None,
    ) -> None:
        """Record how ``stage`` ended: in success with what it answered, or in a failure.

        A stage that is not open is not ended: nothing is written for it.
        """
        with self._lock:
            opened = self._open.pop(stage, None)
            if opened is None:
                return
            started, began = opened
            response = sanitize_summary(response_summary or {}, redact=self._redact)
            if error is not None:
                response = {
                    **response,
                    "error": {
                        "error_code": getattr(error, "error_code", WsimError.error_code),
                        "message": _text(str(error), self._redact),
                    },
                }
            self._write(
                started.model_copy(
                    update={
                        "run_id": self.run_id,
                        "status": "succeeded" if error is None else "failed",
                        "finished_at": _now(),
                        "elapsed_ms": max((self._clock() - began) * 1000.0, 0.0),
                        "response_summary": response,
                    }
                )
            )

    @contextmanager
    def stage(
        self, stage: JobStageName, *, request_summary: Mapping[str, Any]
    ) -> Iterator[_StageAnswer]:
        """Run the block as ``stage``: begun before it, and ended as the block ends."""
        self.begin(stage, request_summary=request_summary)
        answer = _StageAnswer()
        try:
            yield answer
        except BaseException as error:
            self.end(stage, response_summary=answer.response, error=error)
            raise
        self.end(stage, response_summary=answer.response)

    def attach_run(self, run_id: str) -> None:
        """Name the run the job produced on every record of the job, the earlier ones included,
        so that the chain is found by the run as well as by the job and the trace."""
        with self._lock:
            self.run_id = run_id
            for event_id, event in list(self._records.items()):
                if event.run_id is None:
                    self._write(event.model_copy(update={"run_id": run_id}))
                    open_stage = self._stage_of(event_id)
                    if open_stage is not None:
                        started, began = self._open[open_stage]
                        self._open[open_stage] = (
                            started.model_copy(update={"run_id": run_id}),
                            began,
                        )

    def fail_open(self, error: BaseException) -> None:
        """End every stage still open as having failed with ``error``.

        A job that stops early leaves no stage recorded as running: what did run and failed is
        recorded as failed, and what never began is left without a record.
        """
        for stage in PIPELINE_STAGES:
            self.end(stage, error=error)

    # -- what the runner reports ------------------------------------------------------

    def engine_started(self) -> None:
        self.begin("engine_run", request_summary={"phase": "run"})

    def engine_finished(self) -> None:
        self.end("engine_run", response_summary={"state": "results_collected"})

    def analysis_started(self) -> None:
        self.begin("analyze_verify", request_summary={"phase": "traces"})

    def analysis_finished(
        self, output: SimulationRunOutput, events: Sequence[TraceEvent] | None
    ) -> None:
        answer: dict[str, Any] = {
            "packets_verified": len(output.packet_records),
            "control_decisions": len(output.control_replay_entries),
        }
        if events is not None:
            answer["events_verified"] = len(events)
        if self._analysis is not None:
            try:
                answer["analysis"] = sanitize_summary(
                    self._analysis(output, events), redact=self._redact
                )
            except Exception as error:  # a run that ended well is not lost to its analysis
                _logger.exception("the analysis of a job's run failed")
                answer["analysis"] = {
                    "status": "failed",
                    "error": _text(f"{type(error).__name__}: {error}", self._redact),
                }
        self.end("analyze_verify", response_summary=answer)

    def archive_started(self) -> None:
        self.begin("archive", request_summary={"phase": "manifest"})

    def archive_finished(self, manifest: RunManifest) -> None:
        self.attach_run(manifest.run_id)
        self.end(
            "archive",
            response_summary={
                "run_id": manifest.run_id,
                "runner_state": manifest.runner_state.value,
                "build_plan_digest": manifest.build_plan_digest,
                "artifacts": sorted(manifest.artifact_checksums),
            },
        )

    def failed(self, error: BaseException) -> None:
        self.fail_open(error)

    # -- internals ----------------------------------------------------------------------

    def _stage_of(self, event_id: int) -> JobStageName | None:
        for stage, (started, _) in self._open.items():
            if started.event_id == event_id:
                return stage
        return None

    def _write(self, event: JobStageEvent, *, append: bool = False) -> JobStageEvent:
        stored = self._store.record_job_stage_event(event, append=append)
        self._records[stored.event_id] = stored
        return stored


def new_trace_id() -> str:
    """A trace id for a submission: what its call records are found by, beside the job's id."""
    return uuid.uuid4().hex


class ExportDocument(FrozenModel):
    """Call records as one document to download: its text, and what it was exported with."""

    format: str
    """``csv`` or ``json``."""
    content: str
    """The document's text, ready to be written to a file."""
    sha256: str
    """The SHA-256 of ``content`` as UTF-8 bytes."""
    record_count: int
    """How many call records the document holds."""
    records_sha256: str
    """The canonical digest of the records themselves, the same whatever the format."""
    filter: dict[str, str] = {}
    """The filter the records were read under, as ``job_id``, ``run_id`` and ``trace_id``
    name it."""


def records_digest(events: Sequence[JobStageEvent]) -> str:
    """The canonical digest of call records: the same records give the same digest in any format."""
    return sha256_canonical([event.model_dump(mode="json") for event in events])


_FORMULA_LEADS = ("=", "+", "-", "@")


def spreadsheet_safe(value: Any) -> Any:
    """A cell as a spreadsheet may read it without acting on it.

    A spreadsheet evaluates a cell that begins with ``=``, ``+``, ``-`` or ``@`` — after any
    whitespace — as a formula, and a formula can reach further than the cell: follow a link, or
    call out to the host. A name that reaches a CSV export is the client's to choose, so every
    text cell that reads as a formula is written with a leading apostrophe, which spreadsheets
    take as "this is text". Numbers are left as they are: a negative number written as a number
    is not a formula, and a negative number written as text was never meant to be calculated.
    """
    if isinstance(value, str) and value.lstrip()[:1] in _FORMULA_LEADS:
        return "'" + value
    return value


def events_csv(events: Sequence[JobStageEvent]) -> str:
    """Call records as CSV: a header naming each field of a record, then one row per record.

    A text cell that a spreadsheet would read as a formula is written so that it is read as text.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        (
            "event_id",
            "job_id",
            "run_id",
            "trace_id",
            "stage",
            "status",
            "api_path",
            "started_at",
            "finished_at",
            "elapsed_ms",
            "request_summary",
            "response_summary",
        )
    )
    for event in events:
        writer.writerow(
            spreadsheet_safe(cell)
            for cell in (
                event.event_id,
                event.job_id,
                event.run_id or "",
                event.trace_id,
                event.stage,
                event.status,
                event.api_path,
                event.started_at,
                event.finished_at or "",
                "" if event.elapsed_ms is None else f"{event.elapsed_ms:.3f}",
                json.dumps(event.request_summary, sort_keys=True, ensure_ascii=False),
                json.dumps(event.response_summary, sort_keys=True, ensure_ascii=False),
            )
        )
    return buffer.getvalue()


def events_json(events: Sequence[JobStageEvent]) -> str:
    """Call records as one JSON document, the records whole and in the order they were written."""
    records = [event.model_dump(mode="json") for event in events]
    return (
        json.dumps(
            {
                "format": "json",
                "record_count": len(records),
                "records_sha256": sha256_canonical(records),
                "records": records,
            },
            sort_keys=True,
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


def export_stage_events(
    events: Sequence[JobStageEvent], fmt: str, *, filter: Mapping[str, str] | None = None
) -> ExportDocument:
    """The call records ``events`` as a document in ``fmt`` (``csv`` or ``json``).

    The document carries its own digest and the digest of the records, so that two exports of
    one filter can be told equal in either format.
    """
    if fmt not in ("csv", "json"):
        raise WsimError(
            f"a pipeline export is csv or json, not {fmt!r}",
            details={"format": fmt, "reason": "unknown_export_format"},
        )
    content = events_csv(events) if fmt == "csv" else events_json(events)
    return ExportDocument(
        format=fmt,
        content=content,
        sha256=sha256_bytes(content.encode("utf-8")),
        record_count=len(events),
        records_sha256=records_digest(events),
        filter=dict(filter or {}),
    )
