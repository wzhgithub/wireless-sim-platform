"""The framed NDJSON control protocol between the platform and the ``ns-3 + 5G-LENA`` engine.

Control is a conversation of JSON objects, one per line, on the engine's standard input and
output. The platform writes a request and the engine answers it with one frame that carries the
request's ``req_id``. Everything large — the ``BuildPlan``, the ``Materialized IR`` files, a
checkpoint and the traces of a run — goes through the run directory instead and never through
the pipe (ADR-0013).

A request is ``{"req_id": N, "cmd": "...", ...}`` with nine commands::

    hello        protocol_version, run_id, seed
    capability   (nothing)
    prepare      build_plan_path, ir_manifest, checkpoint_path (when the run resumes)
    step_until   target_time_s, progress_interval_s
    snapshot     target_ids
    apply_knob   commit
    checkpoint   out_path
    collect      (nothing)
    shutdown     (nothing)

An answer is ``{"req_id": N, "ok": true, ...}``, or an error envelope
``{"req_id": N, "ok": false, "error_code": "...", "message": "...", "details": {...}}``. What an
answer carries beside those two is the command's own: ``capability`` carries its ``Engine
Capability Manifest`` under the member ``manifest``, never as the answer itself. While it works on
a request the engine may write event frames, which have an ``event`` member and no ``req_id``;
``step_until`` reports ``{"event": "progress", "sim_time_s": ..., "packets": ...}`` that way.
``req_id`` numbers the requests of one engine process from 1 and never repeats, so an answer can
always be told from an answer to another request.

On the engine service
---------------------
Where the engine runs as a service of its own, beside the gateway (ADR-0016), the same frames
travel on a connection to the service's socket instead of on the standard input and output of a
process the gateway started. One connection is one run, and the run is addressed by the first
line of its connection::

    {"ping": 1}
    {"open": 1, "work_dir": "runs/<name>", "seed": 42, "timeout_s": 300}

``open`` starts the run. ``work_dir`` is the run's directory, relative to the work directory that
the gateway and the service both mount at the same path; ``seed`` is the seed the engine process
of this run alone is started with; ``timeout_s`` is how long one request may wait for its answer
before the service ends the run. The service answers ``{"ok": true, "pid": N, "work_dir": ...}``,
or an error envelope that says why it would not, and from there on the nine commands are the
frames above, unchanged: ``req_id`` numbers the requests of the one run the connection serves,
and the service keeps every run's lines, directory and seed apart from every other run's. A
connection opened with ``ping`` asks the service what it is and starts nothing.

This module is the protocol alone: it builds and reads frames and maps an error envelope to the
platform's errors. It starts no process and opens no connection; :mod:`wsim.engine_lena.process`
does the first for a process the gateway started, and :mod:`wsim.engine_lena.service` the second
for a run the engine service serves.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from wsim.contracts import (
    ArtifactIntegrityError,
    CapabilityMismatchError,
    EngineCapabilityManifest,
    EngineExecutionError,
    EngineUnavailableError,
    SchemaValidationError,
    SemanticValidationError,
    WsimError,
)

#: The version of the control protocol these frames are written for.
PROTOCOL_VERSION = "2.0"

#: The nine commands, in the order a run uses them.
COMMANDS: tuple[str, ...] = (
    "hello",
    "capability",
    "prepare",
    "step_until",
    "snapshot",
    "apply_knob",
    "checkpoint",
    "collect",
    "shutdown",
)

#: The ``event`` of the progress frames ``step_until`` writes between its request and its answer.
PROGRESS_EVENT = "progress"

#: The most one frame may occupy. An answer holds the largest of them, the capability manifest
#: or the views of a snapshot, at a few megabytes; an engine writing more without a line break
#: is not speaking the protocol.
MAX_FRAME_BYTES = 64 * 1024 * 1024

#: At most this much of a frame that broke the protocol is quoted in the error.
QUOTED_OUTPUT_CHARS = 2000

#: What the engine reports about itself when it is greeted.
_ENGINE_ID = "ns3-5g-lena"

#: The error envelope's ``error_code`` values the platform has an error of its own for. Every
#: other code is a failure of the engine and is reported as one.
_ERROR_TYPES: Mapping[str, type[WsimError]] = {
    "ENGINE_CAPABILITY_MISMATCH": CapabilityMismatchError,
    "ENGINE_UNAVAILABLE": EngineUnavailableError,
    "ARTIFACT_INTEGRITY_ERROR": ArtifactIntegrityError,
    "SCHEMA_VALIDATION_ERROR": SchemaValidationError,
    "SEMANTIC_VALIDATION_ERROR": SemanticValidationError,
    "ENGINE_TIMEOUT": EngineExecutionError,
}


def engine_failure(message: str, *, reason: str, **details: Any) -> EngineExecutionError:
    """An :class:`EngineExecutionError` (500) whose ``details`` say what went wrong."""
    return EngineExecutionError(message, details={"reason": reason, **details})


def engine_unavailable(message: str, *, reason: str, **details: Any) -> EngineUnavailableError:
    """An :class:`EngineUnavailableError` (503): the engine cannot be run on this host."""
    return EngineUnavailableError(message, details={"reason": reason, **details})


def quoted(text: str) -> str:
    """The start of ``text``, short enough to put into an error message."""
    return text if len(text) <= QUOTED_OUTPUT_CHARS else text[:QUOTED_OUTPUT_CHARS]


def _reject_constant(name: str) -> Any:
    """``NaN`` and the infinities are not JSON; an engine that writes one broke the protocol."""
    raise ValueError(f"{name} is not a JSON value")


def finite_float(token: str) -> float:
    """Read a JSON number that has a fraction or an exponent, if it fits a double.

    ``1e999`` is valid JSON and reads as an infinity without ``parse_constant`` being asked, so
    a number too large for a double is refused here, where it is turned into one.
    """
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"{token} is a number too large for a double")
    return value


def encode_frame(message: Mapping[str, Any]) -> bytes:
    """Serialize ``message`` as one protocol frame: UTF-8 JSON on a single line.

    Keys are sorted and no number may be NaN or infinite, so the same request is always the same
    bytes and nothing that is not JSON ever reaches the engine.

    @raises SchemaValidationError: when ``message`` holds a value JSON cannot write.
    """
    try:
        text = json.dumps(
            dict(message),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        command = message.get("cmd")
        raise SchemaValidationError(
            f"the '{command}' request cannot be written as JSON: {error}",
            details={"reason": "unserializable_request", "command": command},
        ) from error
    return text.encode("utf-8") + b"\n"


def build_request(
    req_id: int, command: str, payload: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The request ``command`` as the engine reads it.

    @raises SchemaValidationError: when ``command`` is not one of the nine.
    """
    if command not in COMMANDS:
        raise SchemaValidationError(
            f"'{command}' is not a command of the engine control protocol",
            details={"command": command, "commands": list(COMMANDS)},
        )
    return {"req_id": req_id, "cmd": command, **dict(payload or {})}


def decode_frame(line: bytes) -> dict[str, Any]:
    """Read one line the engine wrote as a protocol frame.

    Every number in the frame must be finite: one too large for a double (``1e999``) is refused
    like a literal ``NaN`` or ``Infinity``.

    @raises EngineExecutionError: when the line is not UTF-8, not JSON, or not a JSON object.
    """
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError as error:
        raise engine_failure(
            "the engine wrote bytes that are not UTF-8 on its protocol stream",
            reason="protocol_violation",
            violation="not_utf8",
        ) from error
    try:
        frame = json.loads(text, parse_constant=_reject_constant, parse_float=finite_float)
    except ValueError as error:
        raise engine_failure(
            "the engine wrote something that is not JSON on its protocol stream",
            reason="protocol_violation",
            violation="not_json",
            engine_output=quoted(text),
        ) from error
    if not isinstance(frame, dict):
        raise engine_failure(
            "the engine wrote a JSON value that is not an object on its protocol stream",
            reason="protocol_violation",
            violation="not_an_object",
            engine_output=quoted(text),
        )
    return frame


def is_event(frame: Mapping[str, Any]) -> bool:
    """Whether ``frame`` is an asynchronous event of the engine and not an answer."""
    return "req_id" not in frame and isinstance(frame.get("event"), str)


def match_answer(frame: Mapping[str, Any], *, req_id: int, command: str) -> dict[str, Any]:
    """Return ``frame`` once it is the answer to request ``req_id`` of ``command``.

    @raises EngineExecutionError: when the frame answers another request, or has no truth value
        in ``ok``. An answer to another request means the engine lost track of the conversation,
        so nothing it says afterwards can be trusted.
    """
    if "req_id" not in frame:
        raise engine_failure(
            "the engine wrote a frame that is neither an answer nor an event",
            reason="protocol_violation",
            violation="unnumbered_frame",
            command=command,
            expected_req_id=req_id,
            engine_frame=dict(frame),
        )
    found = frame["req_id"]
    if isinstance(found, bool) or not isinstance(found, int) or found != req_id:
        raise engine_failure(
            f"the engine answered request {req_id} ('{command}') with a frame for request"
            f" {found!r}",
            reason="protocol_violation",
            violation="req_id_mismatch",
            command=command,
            expected_req_id=req_id,
            found_req_id=found,
        )
    if not isinstance(frame.get("ok"), bool):
        raise engine_failure(
            f"the engine's answer to '{command}' has no true-or-false 'ok' member",
            reason="protocol_violation",
            violation="no_ok_member",
            command=command,
            engine_frame=dict(frame),
        )
    return dict(frame)


def error_from_envelope(frame: Mapping[str, Any], *, command: str) -> WsimError:
    """The platform's error for an answer of ``ok: false``.

    The engine's ``error_code`` picks the type: a run the engine cannot serve is a
    :class:`CapabilityMismatchError`, an artifact that does not match its digest an
    :class:`ArtifactIntegrityError`, an engine that cannot run an :class:`EngineUnavailableError`,
    and anything else an :class:`EngineExecutionError`.
    """
    code = frame.get("error_code")
    error_type: type[WsimError] = EngineExecutionError
    if isinstance(code, str):
        error_type = _ERROR_TYPES.get(code, EngineExecutionError)
    message = frame.get("message")
    reason = "timeout" if code == "ENGINE_TIMEOUT" else "engine_refused"
    return error_type(
        f"the engine refused '{command}': "
        + (message if isinstance(message, str) and message else "(it gave no message)"),
        details={
            "reason": reason,
            "command": command,
            "req_id": frame.get("req_id"),
            "engine_error_code": code if isinstance(code, str) else None,
            "engine_details": frame.get("details"),
        },
    )


def required_member(
    frame: Mapping[str, Any], member: str, *, kinds: type | tuple[type, ...]
) -> Any:
    """The member ``member`` of an answer, which must be present and of one of ``kinds``.

    @raises EngineExecutionError: when the answer does not carry it as it must.
    """
    value = frame.get(member)
    allowed = kinds if isinstance(kinds, tuple) else (kinds,)
    wrong = value is None or isinstance(value, bool) and bool not in allowed
    if wrong or not isinstance(value, kinds):
        raise engine_failure(
            f"the engine's answer does not carry a usable '{member}'",
            reason="protocol_violation",
            violation="missing_member",
            member=member,
            engine_frame=dict(frame),
        )
    return value


@dataclass(frozen=True, slots=True)
class Hello:
    """What the engine reports about itself in answer to ``hello``."""

    engine_id: str
    lena_version: str
    ns3_version: str
    capability_api: str
    image_digest: str


def checked_hello(frame: Mapping[str, Any], *, seed: int) -> Hello:
    """Check the answer to ``hello`` and return what it says about the engine.

    The answer must speak the protocol this adapter speaks and echo the seed the engine was
    started with: an engine started for another run, or of another protocol, must not be talked
    to any further.

    @raises EngineExecutionError: when the protocol version or the seed echo is not this run's.
    """
    command = "hello"
    found_version = frame.get("protocol_version")
    if found_version != PROTOCOL_VERSION:
        raise engine_failure(
            f"the engine speaks control protocol {found_version!r}, but this adapter speaks"
            f" {PROTOCOL_VERSION!r}",
            reason="protocol_violation",
            violation="protocol_version",
            command=command,
            expected=PROTOCOL_VERSION,
            found=found_version,
        )
    found_seed = frame.get("seed")
    if isinstance(found_seed, bool) or not isinstance(found_seed, int) or found_seed != seed:
        raise engine_failure(
            f"the engine was started with seed {seed} and greeted with seed {found_seed!r}",
            reason="protocol_violation",
            violation="seed_echo",
            command=command,
            expected=seed,
            found=found_seed,
        )
    api = frame.get("capability_api")
    if not isinstance(api, str) or not api:
        raise engine_failure(
            "the engine's greeting does not say which Engine Capability API it provides",
            reason="protocol_violation",
            violation="capability_api",
            command=command,
        )
    try:
        Version(api)
    except InvalidVersion as error:
        raise engine_failure(
            f"the engine's greeting names Engine Capability API {api!r}, which is not a version",
            reason="protocol_violation",
            violation="capability_api",
            command=command,
            found=api,
        ) from error
    members: dict[str, str] = {}
    for member in ("engine_id", "lena_version", "ns3_version", "image_digest"):
        value = frame.get(member)
        members[member] = value if isinstance(value, str) else ""
    if members["engine_id"] and members["engine_id"] != _ENGINE_ID:
        raise engine_failure(
            f"the process that answered 'hello' is '{members['engine_id']}', not the ns-3 +"
            " 5G-LENA engine",
            reason="protocol_violation",
            violation="engine_id",
            command=command,
            found=members["engine_id"],
        )
    return Hello(
        engine_id=members["engine_id"],
        lena_version=members["lena_version"],
        ns3_version=members["ns3_version"],
        capability_api=api,
        image_digest=members["image_digest"],
    )


def checked_manifest(frame: Mapping[str, Any]) -> EngineCapabilityManifest:
    """The capability manifest an answer to ``capability`` carries, checked against the contract.

    The manifest is the answer's member ``manifest``: the answer is
    ``{"req_id": N, "ok": true, "manifest": {...}}``. An engine that answers with the manifest's
    own members in place of the answer, which is the form the runner had before it was repaired,
    is refused with a reason that says so: that identifies the engine's build.

    @raises EngineExecutionError: when the answer carries none, or one that is not a manifest of
        the frozen form. A manifest the platform cannot read is a faulty engine, not a bad request.
    """
    command = "capability"
    manifest = frame.get("manifest")
    if not isinstance(manifest, dict):
        if "engine_capability_api" in frame:
            raise engine_failure(
                "the engine answered 'capability' with the Engine Capability Manifest's own members"
                " in the answer itself: the protocol carries the manifest under the member"
                " 'manifest'",
                reason="protocol_violation",
                violation="manifest_not_nested",
                command=command,
                engine_frame=dict(frame),
            )
        raise engine_failure(
            "the engine answered 'capability' without a manifest",
            reason="protocol_violation",
            violation="missing_member",
            member="manifest",
            command=command,
        )
    try:
        return EngineCapabilityManifest.model_validate(manifest)
    except ValidationError as error:
        raise engine_failure(
            "the engine published a capability manifest that does not fit the frozen"
            " EngineCapabilityManifest",
            reason="invalid_engine_output",
            violations=[
                {"path": list(issue["loc"]), "message": issue["msg"]} for issue in error.errors()
            ],
        ) from error
