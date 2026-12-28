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
      "base_seed": "<the seed of the run>",
      "packet_record_count": <records adjudicated so far, over the whole run>,
      "engine_event_count": <events traced so far, over the whole run>,
      "state": { <the engine's own state, in :func:`encode` form> }
    }

The state is what the run needs to go on, and what it produced so far only as counts and sums:
a checkpoint stays small however long the run already was. A run resumed from one reports the
records and events it makes from the checkpoint on; the reference engine sums its metrics over
the whole run with what the checkpoint kept (:mod:`wsim.engine_ref.checkpoint_state`).

Reading a checkpoint is reading data, never code. Nothing in the file names a module, a class or
a function to import or call: the marks it may carry are a fixed few, each read by its own rule,
an array's type must be one of a listed set of numeric types, and the document may not be nested
beyond a fixed depth.

A checkpoint is read in two steps, and each has its own refusal. The file's SHA-256 is compared
with the digest the caller expects first: a file that differs from what was saved is damaged, and
is refused with :class:`~wsim.contracts.errors.ArtifactIntegrityError` (409). The content is then
parsed and checked: a file that is not a checkpoint of this format is refused with
:class:`~wsim.contracts.errors.SchemaValidationError` (400).

:func:`encode` and :func:`decode` carry Python values through JSON without loss: a tuple comes
back a tuple, a set a set, an infinite float an infinite float.
"""

from __future__ import annotations

import enum
import hashlib
import json
import math
import os
import tempfile
from collections.abc import Container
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


#: Deepest a checkpoint's state may nest. A document nested deeper is refused, before reading it
#: could exhaust the stack.
MAX_DEPTH = 64
#: The types a marked array may have: plain numbers, and nothing a dtype string could construct.
ARRAY_DTYPES = frozenset(
    {
        "bool",
        "int8",
        "int16",
        "int32",
        "int64",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "float32",
        "float64",
    }
)


def encode(value: Any) -> Any:
    """Write ``value`` as JSON data it can be read back from exactly.

    Numbers, strings, booleans and ``None`` pass as they are, with one exception: a float that is
    infinite or not a number is written as ``{"$number": "inf" | "-inf" | "nan"}``, because JSON
    has no way to write it. A list stays a list. Everything else is written as a marked object: a
    tuple as ``{"$tuple": [...]}``, a set as ``{"$set": [...]}`` in a fixed order, a mapping whose
    keys are not all strings as ``{"$map": [[key, value], ...]}`` in its own order, and a NumPy
    array as ``{"$array": [dtype, shape, values]}``. An engine may mark a reference between its
    own runtime objects with a key beginning ``"$ref:"``; the value is read back as written.

    An enumeration value is not written: a checkpoint names no class, so an engine writes the
    value of one itself, in a field whose reader knows what it means.
    """
    return _encode(value, set())


def _encode(value: Any, stack: set[int]) -> Any:
    if value is None or type(value) is str or type(value) is bool:
        return value
    if type(value) is int:
        return value
    if type(value) is float:
        if math.isfinite(value):
            return value
        return {"$number": "nan" if math.isnan(value) else "inf" if value > 0 else "-inf"}
    if isinstance(value, (str, bool)):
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
        kind = value.dtype.kind
        flat = value.ravel()
        if kind in ("i", "u", "b") or (kind == "f" and np.isfinite(flat).all()):
            values = flat.tolist()
        else:
            values = _encode(flat.tolist(), stack)
        return {"$array": [str(value.dtype), list(value.shape), values]}
    if isinstance(value, enum.Enum):
        raise WsimError(
            "a checkpoint holds no enumeration value: write its value instead",
            details={"reason": "unencodable_value", "type": type(value).__name__},
        )
    if isinstance(value, dict):
        identity = id(value)
        if identity in stack:
            raise WsimError("a checkpoint cannot hold a value that contains itself")
        stack.add(identity)
        try:
            if all(type(key) is str or isinstance(key, str) for key in value):
                return {key: _encode(item, stack) for key, item in value.items()}
            return {
                "$map": [[_encode(key, stack), _encode(item, stack)] for key, item in value.items()]
            }
        finally:
            stack.remove(identity)
    if isinstance(value, (set, frozenset)):
        identity = id(value)
        if identity in stack:
            raise WsimError("a checkpoint cannot hold a value that contains itself")
        stack.add(identity)
        try:
            members = sorted(
                (_encode(item, stack) for item in value),
                key=lambda item: canonical_json_bytes(item),
            )
        finally:
            stack.remove(identity)
        return {"$set": members}
    if isinstance(value, tuple):
        return {"$tuple": [_encode(item, stack) for item in value]}
    if isinstance(value, list):
        identity = id(value)
        if identity in stack:
            raise WsimError("a checkpoint cannot hold a value that contains itself")
        stack.add(identity)
        try:
            return [_encode(item, stack) for item in value]
        finally:
            stack.remove(identity)
    raise WsimError(
        f"a checkpoint cannot hold a value of type {type(value).__name__}",
        details={"reason": "unencodable_value", "type": type(value).__name__},
    )


def decode(data: Any) -> Any:
    """Read back what :func:`encode` wrote. Anything else is refused as invalid.

    Reading imports nothing and calls nothing named in ``data``. A value is one of the marks this
    format defines, each read by its own rule, or it is refused.
    """
    return _decode(data, 0)


def _decode(data: Any, depth: int) -> Any:
    if depth > MAX_DEPTH:
        raise _invalid(f"a value of the checkpoint's state is nested deeper than {MAX_DEPTH}")
    if data is None or isinstance(data, (str, bool, int, float)):
        return data
    if isinstance(data, list):
        return [_decode(item, depth + 1) for item in data]
    if not isinstance(data, dict):
        raise _invalid("a value of the checkpoint's state is neither a list nor an object")
    if not any(key.startswith("$") for key in data):
        return {key: _decode(item, depth + 1) for key, item in data.items()}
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
        return tuple(_decode(item, depth + 1) for item in items)
    if set(data) == {"$set"}:
        items = data["$set"]
        if not isinstance(items, list):
            raise _invalid("a marked set of the checkpoint is not a list")
        return {_decode(item, depth + 1) for item in items}
    if set(data) == {"$map"}:
        items = data["$map"]
        if not isinstance(items, list) or not all(
            isinstance(pair, list) and len(pair) == 2 for pair in items
        ):
            raise _invalid("a marked mapping of the checkpoint is not a list of pairs")
        mapping: dict[Any, Any] = {}
        for key, item in items:
            mapping[_decode(key, depth + 1)] = _decode(item, depth + 1)
        return mapping
    if set(data) == {"$array"}:
        dtype, shape, flat = data["$array"]
        if dtype not in ARRAY_DTYPES:
            raise _invalid(
                f"a marked array of the checkpoint is of type {dtype!r}, which is not one of"
                " the numeric types a checkpoint may hold"
            )
        try:
            return np.asarray(_decode(flat, depth + 1), dtype=str(dtype)).reshape(
                [int(size) for size in shape]
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise _invalid("a marked array of the checkpoint cannot be read") from error
    raise _invalid("a marked value of the checkpoint carries a mark this build does not know")


def ensure_finite_numbers(
    value: Any, infinite_allowed: Container[str], *, where: str = "state", depth: int = 0
) -> None:
    """Refuse a number in a state's JSON that is NaN, or infinite outside the fields
    ``infinite_allowed`` names.

    Time, power and loss must be finite numbers for anything to be computed from them. A few
    quantities are infinite by nature in an engine — an open end of an interval, a signal power
    that is absent — and the fields holding them are named in ``infinite_allowed``. ``NaN`` is
    never a value an engine computes with.

    This reads the state as it stands in the file, before :func:`decode`, where such a number is
    still the marked object ``{"$number": ...}`` under the name of its field; a plain JSON number
    in the file is finite, because :func:`parse_checkpoint` refuses any other.
    """
    if depth > MAX_DEPTH:
        raise _invalid(f"a value of the {where} is nested deeper than {MAX_DEPTH}")
    if isinstance(value, dict):
        if set(value) == {"$number"}:
            if value["$number"] == "nan":
                raise _invalid(f"a value of the {where} is NaN, which stands for no number")
            raise _invalid(
                "a value of the state is infinite where only a finite number is meaningful"
                f" ({value['$number']})"
            )
        for key, item in value.items():
            # A marked number sits under the name of its field: that name says whether it may be
            # infinite at all.
            if (
                isinstance(item, dict)
                and set(item) == {"$number"}
                and item["$number"] != "nan"
                and key in infinite_allowed
            ):
                continue
            ensure_finite_numbers(item, infinite_allowed, where=where, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            ensure_finite_numbers(item, infinite_allowed, where=where, depth=depth + 1)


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


def read_checkpoint(
    checkpoint_path: Path,
    expected_sha256: str,
    *,
    infinite_allowed: Container[str] = frozenset(),
) -> Checkpoint:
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
    return parse_checkpoint(data, location, infinite_allowed=infinite_allowed)


def parse_checkpoint(
    data: bytes,
    location: Path,
    *,
    infinite_allowed: Container[str] = frozenset(),
) -> Checkpoint:
    """Check that ``data`` is a checkpoint of this format and read it.

    ``infinite_allowed`` names the fields of the engine's state in which an infinite number is
    legitimate; everywhere else, and everywhere for ``NaN``, such a number refuses the file.
    """
    try:
        document = json.loads(
            data.decode("utf-8"),
            parse_constant=_reject_json_constant,
            parse_float=_finite_json_float,
        )
    except (UnicodeDecodeError, ValueError) as error:
        raise SchemaValidationError(
            f"the checkpoint at {location} is not a JSON document: {error}",
            details={"path": str(location), "reason": "checkpoint_not_json"},
        ) from error
    except RecursionError as error:
        raise SchemaValidationError(
            f"the checkpoint at {location} is nested too deeply to be read",
            details={"path": str(location), "reason": "checkpoint_too_deeply_nested"},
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
        ensure_finite_numbers(document["state"], infinite_allowed)
        state = decode(document["state"])
    except SchemaValidationError:
        raise
    except (WsimError, KeyError, IndexError, TypeError, ValueError, RecursionError) as error:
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


def _finite_json_float(text: str) -> float:
    """Read a JSON number as a float, refusing one too large for one: ``1e999`` would read as
    infinity, and JSON has no infinity."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is too large for a finite number")
    return value


def _invalid(
    message: str, *, location: Path | None = None, reason: str = "not_a_checkpoint"
) -> SchemaValidationError:
    return SchemaValidationError(
        f"{message}" + (f": {location}" if location is not None else ""),
        details={"path": None if location is None else str(location), "reason": reason},
    )


__all__ = [
    "ARRAY_DTYPES",
    "CHECKPOINT_FORMAT",
    "CHECKPOINT_VERSION",
    "Checkpoint",
    "HEADER_FIELDS",
    "MAX_DEPTH",
    "decode",
    "ensure_finite_numbers",
    "encode",
    "parse_checkpoint",
    "read_checkpoint",
    "write_checkpoint",
]
