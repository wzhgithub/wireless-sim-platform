"""Deterministic checkpoints of a simulation run: the file ``CheckpointableEngineAdapter`` keeps.

A checkpoint is one JSON document in canonical form: its keys are sorted, its bytes depend on the
engine's state alone, and it writes no number that JSON cannot (an infinite or not-a-number value
is written as a marked object). The same state therefore always gives the same file and the same
SHA-256, on every host. It holds::

    {
      "checkpoint_format": "wsim-engine-checkpoint",
      "checkpoint_version": "1",
      "engine": "<which engine wrote it>",
      "sim_time_s": <the virtual time it was taken at>,
      "build_plan_digest": "<the BuildPlan of the run>",
      "base_seed": <the seed of the run>,
      "packet_record_count": <records adjudicated so far>,
      "engine_event_count": <events traced so far>,
      "state": { <the engine's own state, in :func:`encode` form> }
    }

The reference engine writes and reads ``state`` in
:mod:`wsim.engine_ref.checkpoint_state`; the format, the digest and the refusals live here.

A checkpoint is read in two steps, and each has its own refusal. The file's SHA-256 is compared
with the digest the caller expects first: a file that differs from what was saved is damaged, and
is refused with :class:`~wsim.contracts.errors.ArtifactIntegrityError` (409). The content is then
parsed and checked: a file that is not a checkpoint of this format is refused with
:class:`~wsim.contracts.errors.SchemaValidationError` (400).

:func:`encode` and :func:`decode` carry Python values through JSON without loss: a tuple comes
back a tuple, a set a set, an infinite float an infinite float.
"""

from __future__ import annotations

import base64
import enum
import hashlib
import importlib
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from wsim.contracts import (
    ArtifactIntegrityError,
    ResourceNotFoundError,
    SchemaValidationError,
    WsimError,
    canonical_json_bytes,
)

#: What the document is: the mark of an engine checkpoint.
CHECKPOINT_FORMAT = "wsim-engine-checkpoint"
#: The only version of the format this build reads and writes.
CHECKPOINT_VERSION = "1"

#: The fields every checkpoint carries next to the engine's state.
HEADER_FIELDS = (
    "checkpoint_format",
    "checkpoint_version",
    "engine",
    "sim_time_s",
    "build_plan_digest",
    "base_seed",
    "packet_record_count",
    "engine_event_count",
)


@dataclass(frozen=True)
class Checkpoint:
    """A checkpoint read back and found sound: what it says of the run, and the engine's state."""

    engine: str
    sim_time_s: float
    build_plan_digest: str
    base_seed: int
    packet_record_count: int
    engine_event_count: int
    state: Any


# ---------------------------------------------------------------------------
# Values through JSON
# ---------------------------------------------------------------------------


def encode(value: Any) -> Any:
    """Write ``value`` as JSON data it can be read back from exactly.

    Numbers, strings, booleans and ``None`` pass as they are, with one exception: a float that is
    infinite or not a number is written as ``{"$number": "inf" | "-inf" | "nan"}``, because JSON
    has no way to write it. A list stays a list. Everything else is written as a marked object: a
    tuple as ``{"$tuple": [...]}``, a set as ``{"$set": [...]}`` in a fixed order, a mapping whose
    keys are not all strings as ``{"$map": [[key, value], ...]}`` in its own order, an enumeration
    value as ``{"$enum": ["module.Class", value]}``, bytes as ``{"$bytes": "<base64>"}`` and a
    NumPy array as ``{"$array": [dtype, shape, values]}``. An engine may mark a reference between
    its own runtime objects with a key beginning ``"$ref:"``; the value is read back as written.
    """
    return _encode(value, ())


def _encode(value: Any, stack: tuple[int, ...]) -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return {"$number": "nan" if math.isnan(value) else "inf" if value > 0 else "-inf"}
    if isinstance(value, np.generic):
        return _encode(value.item(), stack)
    if isinstance(value, np.ndarray):
        return {
            "$array": [str(value.dtype), list(value.shape), _encode(value.ravel().tolist(), stack)]
        }
    if isinstance(value, enum.Enum):
        kind = type(value)
        return {"$enum": [f"{kind.__module__}.{kind.__qualname__}", _encode(value.value, stack)]}
    if isinstance(value, bytes):
        return {"$bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, dict):
        identity = id(value)
        if identity in stack:
            raise WsimError("a checkpoint cannot hold a value that contains itself")
        if all(isinstance(key, str) for key in value):
            return {key: _encode(item, (*stack, identity)) for key, item in value.items()}
        return {
            "$map": [[_encode(key, stack), _encode(item, stack)] for key, item in value.items()]
        }
    if isinstance(value, (set, frozenset)):
        identity = id(value)
        if identity in stack:
            raise WsimError("a checkpoint cannot hold a value that contains itself")
        members = sorted(
            (_encode(item, (*stack, identity)) for item in value),
            key=lambda item: canonical_json_bytes(item),
        )
        return {"$set": members}
    if isinstance(value, tuple):
        return {"$tuple": [_encode(item, stack) for item in value]}
    if isinstance(value, list):
        identity = id(value)
        if identity in stack:
            raise WsimError("a checkpoint cannot hold a value that contains itself")
        return [_encode(item, (*stack, identity)) for item in value]
    raise WsimError(
        f"a checkpoint cannot hold a value of type {type(value).__name__}",
        details={"reason": "unencodable_value", "type": type(value).__name__},
    )


def decode(data: Any) -> Any:
    """Read back what :func:`encode` wrote. Anything else is refused as invalid."""
    if data is None or isinstance(data, (str, bool, int, float)):
        return data
    if isinstance(data, list):
        return [decode(item) for item in data]
    if not isinstance(data, dict):
        raise _invalid("a value of the checkpoint's state is neither a list nor an object")
    if not any(key.startswith("$") for key in data):
        return {key: decode(item) for key, item in data.items()}
    if len(data) == 1 and next(iter(data)).startswith("$ref:"):
        # A reference between the engine's runtime objects: the engine joins it when it reads
        # its state, and what it names is not this format's business.
        return dict(data)
    if set(data) == {"$number"}:
        marks = {"inf": math.inf, "-inf": -math.inf, "nan": math.nan}
        if data["$number"] not in marks:
            raise _invalid("a marked number of the checkpoint is not inf, -inf or nan")
        return marks[str(data["$number"])]
    if set(data) == {"$tuple"}:
        items = data["$tuple"]
        if not isinstance(items, list):
            raise _invalid("a marked tuple of the checkpoint is not a list")
        return tuple(decode(item) for item in items)
    if set(data) == {"$set"}:
        items = data["$set"]
        if not isinstance(items, list):
            raise _invalid("a marked set of the checkpoint is not a list")
        return {decode(item) for item in items}
    if set(data) == {"$map"}:
        items = data["$map"]
        if not isinstance(items, list) or not all(
            isinstance(pair, list) and len(pair) == 2 for pair in items
        ):
            raise _invalid("a marked mapping of the checkpoint is not a list of pairs")
        mapping: dict[Any, Any] = {}
        for key, item in items:
            mapping[decode(key)] = decode(item)
        return mapping
    if set(data) == {"$enum"}:
        name, raw = data["$enum"]
        if not isinstance(name, str) or "." not in name:
            raise _invalid("a marked enumeration of the checkpoint names no class")
        module_name, _, attribute = name.rpartition(".")
        try:
            kind = getattr(importlib.import_module(module_name), attribute)
            return kind(raw)
        except (ImportError, AttributeError, TypeError, ValueError) as error:
            raise _invalid(
                f"the checkpoint names an enumeration value {name!r} that cannot be read"
            ) from error
    if set(data) == {"$array"}:
        dtype, shape, flat = data["$array"]
        try:
            return np.asarray(decode(flat), dtype=str(dtype)).reshape([int(size) for size in shape])
        except (TypeError, ValueError) as error:
            raise _invalid("a marked array of the checkpoint cannot be read") from error
    if set(data) == {"$bytes"}:
        try:
            return base64.b64decode(str(data["$bytes"]), validate=True)
        except (ValueError, TypeError) as error:
            raise _invalid("marked bytes of the checkpoint are not base64") from error
    raise _invalid("a marked value of the checkpoint carries a mark this build does not know")


# ---------------------------------------------------------------------------
# Writing and reading a checkpoint
# ---------------------------------------------------------------------------


def write_checkpoint(
    out_path: Path,
    *,
    engine: str,
    sim_time_s: float,
    build_plan_digest: str,
    base_seed: int,
    packet_record_count: int,
    engine_event_count: int,
    state: Any,
) -> tuple[float, str]:
    """Write a checkpoint to ``out_path``; return the virtual time and the SHA-256 of the file.

    The file is assembled under a temporary name beside ``out_path`` and moved into place in one
    step, so an interrupted write never leaves half a checkpoint behind.
    """
    document = {
        "checkpoint_format": CHECKPOINT_FORMAT,
        "checkpoint_version": CHECKPOINT_VERSION,
        "engine": engine,
        "sim_time_s": float(sim_time_s),
        "build_plan_digest": build_plan_digest,
        "base_seed": int(base_seed),
        "packet_record_count": int(packet_record_count),
        "engine_event_count": int(engine_event_count),
        "state": encode(state),
    }
    data = canonical_json_bytes(document)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=out_path.parent, prefix=".checkpoint-", suffix=".json"
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, out_path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return float(sim_time_s), hashlib.sha256(data).hexdigest()


def read_checkpoint(checkpoint_path: Path, expected_sha256: str) -> Checkpoint:
    """Read the checkpoint at ``checkpoint_path`` once it matches ``expected_sha256``.

    Raises :class:`~wsim.contracts.errors.ResourceNotFoundError` when there is no such file,
    :class:`~wsim.contracts.errors.ArtifactIntegrityError` when its content does not hash to the
    expected digest, and :class:`~wsim.contracts.errors.SchemaValidationError` when what it holds
    is not a checkpoint of this format.
    """
    location = Path(checkpoint_path)
    try:
        data = location.read_bytes()
    except FileNotFoundError as error:
        raise ResourceNotFoundError(
            f"there is no checkpoint at {location}",
            details={"path": str(location), "reason": "checkpoint_not_found"},
        ) from error
    except OSError as error:
        raise WsimError(
            f"the checkpoint at {location} could not be read: {error}",
            details={"path": str(location), "reason": "checkpoint_unreadable"},
        ) from error
    digest = hashlib.sha256(data).hexdigest()
    if digest != str(expected_sha256).strip().lower():
        raise ArtifactIntegrityError(
            f"the checkpoint at {location} hashes to {digest}, not to the expected sha256"
            f" {expected_sha256}: it is not the file that was saved",
            details={
                "path": str(location),
                "reason": "checkpoint_digest_mismatch",
                "expected_sha256": expected_sha256,
                "actual_sha256": digest,
            },
        )
    return parse_checkpoint(data, location)


def parse_checkpoint(data: bytes, location: Path) -> Checkpoint:
    """Check that ``data`` is a checkpoint of this format and read it."""
    try:
        document = json.loads(data.decode("utf-8"), parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError) as error:
        raise SchemaValidationError(
            f"the checkpoint at {location} is not a JSON document: {error}",
            details={"path": str(location), "reason": "checkpoint_not_json"},
        ) from error
    if not isinstance(document, dict):
        raise _invalid("a checkpoint is a JSON object", location=location)
    missing = [name for name in HEADER_FIELDS + ("state",) if name not in document]
    if missing:
        raise _invalid(f"a checkpoint is missing {', '.join(missing)}", location=location)
    if document["checkpoint_format"] != CHECKPOINT_FORMAT:
        raise _invalid("a file that is not an engine checkpoint", location=location)
    if document["checkpoint_version"] != CHECKPOINT_VERSION:
        raise _invalid(
            f"a checkpoint of version {document['checkpoint_version']!r}, which this build does"
            f" not read (it reads {CHECKPOINT_VERSION!r})",
            location=location,
            reason="unsupported_checkpoint_version",
        )
    if not isinstance(document["engine"], str) or not document["engine"]:
        raise _invalid("a checkpoint names no engine", location=location)
    time_s = document["sim_time_s"]
    if (
        isinstance(time_s, bool)
        or not isinstance(time_s, (int, float))
        or not math.isfinite(time_s)
        or time_s < 0
    ):
        raise _invalid(
            "a checkpoint's sim_time_s is not a non-negative finite number", location=location
        )
    plan_digest = document["build_plan_digest"]
    if (
        not isinstance(plan_digest, str)
        or len(plan_digest) != 64
        or any(c not in "0123456789abcdef" for c in plan_digest)
    ):
        raise _invalid(
            "a checkpoint's build_plan_digest is not a SHA-256 digest", location=location
        )
    seed = document["base_seed"]
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise _invalid("a checkpoint's base_seed is not an integer", location=location)
    counts = []
    for name in ("packet_record_count", "engine_event_count"):
        count = document[name]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise _invalid(
                f"a checkpoint's {name} is not a non-negative integer", location=location
            )
        counts.append(count)
    if not isinstance(document["state"], dict):
        raise _invalid("a checkpoint's state is not an object", location=location)
    try:
        state = decode(document["state"])
    except (WsimError, KeyError, TypeError, ValueError) as error:
        raise _invalid(
            f"the state of the checkpoint cannot be read: {error}", location=location
        ) from error
    return Checkpoint(
        engine=str(document["engine"]),
        sim_time_s=float(time_s),
        build_plan_digest=plan_digest,
        base_seed=int(seed),
        packet_record_count=counts[0],
        engine_event_count=counts[1],
        state=state,
    )


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"{token} is not a value JSON can write")


def _invalid(
    message: str, *, location: Path | None = None, reason: str = "not_a_checkpoint"
) -> SchemaValidationError:
    return SchemaValidationError(
        f"{message}" + (f": {location}" if location is not None else ""),
        details={"path": None if location is None else str(location), "reason": reason},
    )


__all__ = [
    "CHECKPOINT_FORMAT",
    "CHECKPOINT_VERSION",
    "Checkpoint",
    "HEADER_FIELDS",
    "decode",
    "encode",
    "parse_checkpoint",
    "read_checkpoint",
    "write_checkpoint",
]
