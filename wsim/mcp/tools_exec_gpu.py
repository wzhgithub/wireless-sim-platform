"""The MCP tools of execution, analysis, GPU compute and administration.

Six tools, each a thin adapter over what the platform already does. ``manage_run`` lists the
runs, jobs and experiments the signed-in user may see, reads a run, exports its playback and
submits the job that reproduces it. ``run_analysis`` and ``algorithm_lab`` ask what
:class:`~wsim.gateway.twin_analysis.TwinAnalyses` computes: a coverage field against its
baseline, why a metric moved, which stations to leave on, the field dictionary of the Run Data
Center, and the algorithms benchmarked against one another. ``gpu_compute_kernel`` runs the
compute kernels directly, on the compute backend the caller names. ``manage_scheduler`` reads
and steers the job scheduler, for an Administrator alone, and ``manage_gpu_host`` reads what
the compute host is and holds. No physics, no authorization rule and no response shape is
written a second time here, and nothing is read from a file of the host: every argument is a
value the caller sent, never a path.

**Who sees what.** A tool answers only for what its caller may read. A run, a job, an
experiment, a session or a venue that belongs to another user is not found (404), exactly as
it is over HTTP, whatever the caller already knows about it; an Administrator reads
everything. The gateway's own checks carry this, with two exceptions, which this module guards
itself: a run that ``reproduce`` is asked to run again is read as its caller may read it first,
since :meth:`GatewayService.reproduce` answers for whoever asks, as the gateway's own route
reads it; and a coverage field the gateway keeps is compared only for a user who may read the
venue it was computed over, which the gateway's own route for a difference does not ask.
``manage_scheduler`` is an Administrator's alone: anyone else is refused (403) for a read as
for a change, in the words of the gateway's own administrator routes, and a refused attempt to
change something is written to the audit records as it is there.

**Arguments.** An argument that is missing, of the wrong type or outside its range is refused
with ``SCHEMA_VALIDATION_ERROR`` (400) before anything is looked up or computed, and the
refusal names the argument. An argument sent as ``null`` counts as one that was not sent. A
``bool`` is never read as a number or a count, in an argument of a tool as in a numeric field
of a contract object it holds. A number that is not finite is outside every range; so are a
whole number too large for any float and a seed or a count beyond the largest integer of 64
bits. A string that cannot be written as UTF-8 — a lone surrogate, which a document can carry
as an escape — is refused wherever it lies among objects and arrays, and so is an array or an
object that contains itself. A refusal the platform itself raises — of a contract object, by a
kernel, by an analysis — is passed on as it is.

**Size.** A listing holds at most 200 entries and a page of playback at most 200 windows. The
arrays of a kernel's answer hold at most :data:`MAX_ANSWER_VALUES` values over all of them, and
a call that would make more is refused (400) with the most it may name, so that an answer is
sent whole inside the context budget and no call makes the server hold a result of a size the
caller chose. An export of a run holds at most 200 windows and :data:`MAX_EXPORT_BYTES` as it
is sent — its text inside the JSON of the answer — and is refused for a caller whose own
context budget is smaller than it, as it is for one that is larger than the bound. A number of
a kernel's answer that is NaN or infinite is written ``null``, which is how JSON writes no
number.

**Compute backends.** A compute backend that is named and is not there is refused (503
``ENGINE_UNAVAILABLE``) and is never stood in for by another: a call that names ``cuda`` or
``torch_cpu`` is never answered by NumPy. Apple's MPS is no compute backend of the platform
and is refused (400).

Nothing is kept between calls: the module holds its functions and read-only tables alone,
every input schema is made for the server that registers the tools, and a tool works only from
the context and the arguments of its own call.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Callable, Iterator, Sequence
from enum import Enum
from itertools import chain
from math import isqrt
from typing import TYPE_CHECKING, Any, get_args

import numpy as np
from pydantic import BaseModel, ValidationError

from wsim.compute.arbiter import acquire_host_gpu_lease
from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.compute.kernels.coupling import (
    compute_band_overlap,
    compute_in_band_power_dbm,
    coupling_prune_mask,
    pairwise_geometry,
)
from wsim.compute.kernels.coverage_batch import compute_coverage_batch
from wsim.compute.kernels.doppler_matrix import compute_doppler_matrix
from wsim.compute.kernels.link_budget_batch import compute_link_budget_batch
from wsim.compute.kernels.monte_carlo_sweep import run_monte_carlo_sweep
from wsim.compute.kernels.orbit_visibility import (
    OrbitArrays,
    compute_inter_satellite_los,
    compute_visibility_matrix,
    compute_walker_positions,
)
from wsim.compute.kernels.ray_aabb import AabbArrays, intersect_rays_aabbs
from wsim.contracts import (
    ForbiddenError,
    JobStatus,
    ReplayMode,
    ReproduceRequest,
    ResourceNotFoundError,
    SchedulerControlPatch,
    SchemaValidationError,
    WsimError,
)
from wsim.contracts.errors import EngineUnavailableError
from wsim.contracts.twin import AlgorithmBenchmarkInput, StationRecommendationRequest
from wsim.gateway import identity, listings
from wsim.gateway.constellation_view import list_constellations
from wsim.gateway.service import (
    ACTION_DIAGNOSTIC_STEP,
    ACTION_SCHEDULER_CONTROL,
    MAX_JOB_WORKERS,
)
from wsim.gateway.twin_analysis import CoverageDeltaRequest
from wsim.mcp import McpContext, McpServer, ToolSpec, strict_json_text
from wsim.twin.replay import MAX_WINDOW_MS

if TYPE_CHECKING:  # the gateway is heavy; its type is needed for annotations alone
    from wsim.gateway.service import GatewayService

__all__ = [
    "MAX_ANSWER_VALUES",
    "MAX_EXPORT_BYTES",
    "MAX_EXPORT_FRAMES",
    "MAX_LIMIT",
    "MAX_STATIONS",
    "register_exec_gpu_tools",
]

# ---------------------------------------------------------------------------
# What each tool is asked by, and how much it answers
# ---------------------------------------------------------------------------

_RUN_ACTIONS = (
    "list_runs",
    "list_jobs",
    "list_experiments",
    "get_run",
    "get_metrics",
    "export_run",
    "reproduce",
    "playback_meta",
    "playback_frames",
    "playback_detail",
    "pipeline_events",
)
_ANALYSIS_ACTIONS = ("coverage_delta", "correlation", "recommend_stations", "data_dictionary")
_LAB_ACTIONS = ("list", "run", "compare")
_KERNELS = (
    "link_budget",
    "monte_carlo",
    "coverage",
    "doppler",
    "coupling",
    "ray_aabb",
    "orbit_visibility",
)
_SCHEDULER_ACTIONS = ("status", "control", "diagnostic_step")
_HOST_ACTIONS = (
    "health",
    "host_status",
    "engine_backends",
    "capabilities",
    "list_presets",
    "list_constellations",
)
_FORMATS = ("json", "csv")
_BACKENDS = ("numpy", "torch_cpu", "cuda")

#: What the kernels that compute more than one thing compute, by the name of the kernel. The
#: other five compute one thing each and take no ``operation``.
_OPERATIONS: dict[str, tuple[str, ...]] = {
    "coupling": ("pairwise_geometry", "band_overlap", "in_band_power", "prune_mask"),
    "orbit_visibility": ("walker_positions", "visibility_matrix", "inter_satellite_los"),
}

#: How deeply the arrays of a group of arguments may nest: a number alone, a number or an array
#: of them, or an array of arrays.
_NUMBER, _VECTOR, _TABLE = 0, 1, 2

#: What each kernel takes. A group names how deeply its arrays nest, then the arguments a call
#: cannot do without and those it may name.
_LINK_ARGUMENTS = (
    "distance_m",
    "freq_hz",
    "tx_power_dbm",
    "tx_gain_db",
    "rx_gain_db",
    "bandwidth_hz",
    "noise_figure_db",
    "extra_loss_db",
    "interference_dbm",
    "exponent",
    "reference_distance_m",
)
_LINK_GROUPS = ((_VECTOR, _LINK_ARGUMENTS[:3], _LINK_ARGUMENTS[3:]),)
_SWEEP_GROUPS = ((_NUMBER, ("mean_sinr_db", "shadowing_std_db"), ("outage_threshold_db",)),)
_COVERAGE_GROUPS = (
    (_TABLE, ("grid_xy_m", "station_pos_m"), ()),
    (_VECTOR, ("station_tx_power_dbm", "station_freq_hz"), ("station_tx_gain_db",)),
    (_NUMBER, (), ("grid_height_m", "exponent", "bandwidth_hz", "noise_figure_db")),
)
_DOPPLER_GROUPS = (
    (_TABLE, ("tx_pos_m", "tx_vel_mps", "rx_pos_m", "rx_vel_mps"), ()),
    (_NUMBER, ("carrier_freq_hz",), ()),
)
_GEOMETRY_GROUPS = ((_TABLE, ("source_positions_m", "receiver_positions_m"), ()),)
_OVERLAP_GROUPS = (
    (
        _VECTOR,
        ("src_centers_hz", "src_bandwidths_hz", "dst_centers_hz", "dst_bandwidths_hz"),
        (),
    ),
)
_POWER_GROUPS = (
    (_VECTOR, ("tx_psd_dbm_hz",), ()),
    (_TABLE, ("coupling_db", "rx_gain_db", "overlap_hz"), ()),
)
_PRUNE_GROUPS = (
    (_VECTOR, ("tx_psd_dbm_hz", "noise_dbm"), ()),
    (_TABLE, ("candidate", "overlap_hz", "coupling_db", "rx_gain_db", "distance_m"), ()),
    (_NUMBER, ("min_i_over_n_db",), ("min_rx_interference_dbm", "max_distance_m")),
)
_RAY_GROUPS = ((_TABLE, ("ray_starts_m", "ray_ends_m"), ()),)
_SIGHT_GROUPS = (
    (_TABLE, ("ground_positions_m", "satellite_positions_m"), ()),
    (_NUMBER, (), ("min_elevation_deg",)),
)
_PAIRS_GROUPS = ((_TABLE, ("positions_m",), ()),)
_ORBIT_COLUMNS = ("altitude_m", "inclination_deg", "raan_deg", "phase_deg")

#: The largest whole number a signed 64-bit integer holds. A seed, a count or a window is at
#: most this, which is what the store keeps.
_MAX_INT64 = (1 << 63) - 1

#: The most entries a listing holds and the most windows one page of playback holds; and how
#: many a listing holds where the caller names none, as the gateway's own listings do.
MAX_LIMIT = 200
_DEFAULT_LIMIT = 50

#: The most windows one export of a run writes and how many it writes where none is named.
MAX_EXPORT_FRAMES = 200
_DEFAULT_EXPORT_FRAMES = 20

#: The most bytes an export of a run takes as it is sent: its text inside the JSON of the
#: answer, where a quote or a newline is written as two characters. A caller whose context budget
#: is smaller than this is held to the smaller.
MAX_EXPORT_BYTES = 48 * 1024

#: The most values the arrays of one kernel answer hold, over all of them. A float is written
#: with at most 25 characters in JSON, so an answer at the bound fits the context budget of a
#: caller that names none, and every array of it is sent whole.
MAX_ANSWER_VALUES = 2000

#: The most stations a coverage grid is heard from. The kernel holds several values for every
#: point and every station while it computes, and the answer names a station by its index.
MAX_STATIONS = 200

#: The digest of an archived curve asset, as a dataset is named by one: sixty-four hexadecimal
#: digits in lower case, which is the only form the platform reads a digest in.
_DIGEST = re.compile(r"[0-9a-f]{64}")
#: What may not be inside the name of an asset or of a version: a path or an address is no name.
_NOT_IN_A_NAME = ("/", "\\", "..", "://")

_DEFAULT_TRIALS = 1024
_DEFAULT_SEED = 42
_DEFAULT_FORMAT = "json"
_DEFAULT_METRIC = "delivery_ratio"
_DEFAULT_REPRODUCE = ReproduceRequest()

#: What an audit record calls a refused attempt on each action of the scheduler that changes
#: something, as the gateway's administrator routes write it.
_SCHEDULER_AUDIT = {"control": ACTION_SCHEDULER_CONTROL, "diagnostic_step": ACTION_DIAGNOSTIC_STEP}
_ADMIN_ONLY = "this route is an administrator's alone"

#: MCP's own hint that a tool changes nothing, for the tools that only read or only compute: a
#: client may then call them without asking its user each time.
_READ_ONLY = {"readOnlyHint": True}


# ---------------------------------------------------------------------------
# Reading the arguments
# ---------------------------------------------------------------------------


def _refusal(argument: str, problem: str, **details: Any) -> SchemaValidationError:
    """The refusal of one argument; ``problem`` completes ``the argument <name> ...``."""
    return SchemaValidationError(
        f"the argument {argument!r} {problem}", details={"argument": argument, **details}
    )


def _kind(value: Any) -> str:
    """The JSON name of the type of ``value``, a boolean before an integer as JSON has it."""
    if value is None:
        return "null"
    for python, named in (
        (bool, "boolean"),
        (int, "integer"),
        (float, "number"),
        (str, "string"),
        (dict, "object"),
        (list, "array"),
        (tuple, "array"),
    ):
        if isinstance(value, python):
            return named
    return type(value).__name__


def _wrong_type(name: str, value: Any, expected: str) -> SchemaValidationError:
    return _refusal(
        name, f"must be {expected}, not {_kind(value)}", reason="wrong_type", expected=expected
    )


def _sent(args: dict[str, Any], name: str) -> Any:
    """The argument ``name`` as it was sent: ``None`` when it was not, or was sent as ``null``."""
    return args.get(name)


def _required(args: dict[str, Any], name: str) -> Any:
    value = _sent(args, name)
    if value is None:
        raise _refusal(name, "is required", reason="missing_argument")
    return value


def _shown(bound: float | None) -> str:
    """A bound as a message writes it: a whole number in all of its digits, and another number
    shortly."""
    return f"{bound:g}" if isinstance(bound, float) else str(bound)


def _bounds(low: float | None, high: float | None, *, low_open: bool = False) -> str:
    """``"greater than 0 and at most 60"``, ``"at least 1"``, ``"at most 20"``."""
    lower = (
        None if low is None else ("greater than" if low_open else "at least") + f" {_shown(low)}"
    )
    upper = None if high is None else f"at most {_shown(high)}"
    return " and ".join(part for part in (lower, upper) if part is not None)


def _text_value(name: str, value: Any) -> str:
    """A value that is text a JSON message can carry back."""
    if not isinstance(value, str):
        raise _wrong_type(name, value, "a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(name, "must be UTF-8 text", reason="not_utf8") from None
    return value


def _saying(name: str, text: str) -> str:
    """Text that says something."""
    if not text:
        raise _refusal(name, "must be a non-empty string", reason="empty")
    return text


def _required_text(args: dict[str, Any], name: str) -> str:
    """A text argument the call cannot do without."""
    return _saying(name, _text_value(name, _required(args, name)))


def _text_or_none(args: dict[str, Any], name: str) -> str | None:
    """A text argument that says something where it is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _saying(name, _text_value(name, value))


def _integer_value(name: str, value: Any) -> int:
    """``value`` as a whole number, which a ``bool`` never is."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong_type(name, value, "an integer")
    return value


def _written(whole: int) -> str:
    """``whole`` as a message writes it: in digits or, where it has more digits than Python
    writes out for an integer, by how many bits it has."""
    if abs(whole) <= _MAX_INT64:
        return str(whole)
    return f"an integer with {whole.bit_length()} bits"


def _bounded(name: str, whole: int, at_least: int | None, at_most: int | None) -> int:
    if (at_least is not None and whole < at_least) or (at_most is not None and whole > at_most):
        raise _refusal(
            name,
            f"must be {_bounds(at_least, at_most)}, not {_written(whole)}",
            reason="out_of_range",
            minimum=at_least,
            maximum=at_most,
        )
    return whole


def _integer(
    args: dict[str, Any],
    name: str,
    *,
    default: int,
    at_least: int | None = None,
    at_most: int | None = None,
) -> int:
    """The integer argument ``name`` inside its bounds, where it has any; ``default`` when it is
    left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    return _bounded(name, _integer_value(name, value), at_least, at_most)


def _required_integer(
    args: dict[str, Any], name: str, *, at_least: int | None = None, at_most: int | None = None
) -> int:
    """The integer argument ``name`` inside its bounds, which the call cannot do without."""
    return _bounded(name, _integer_value(name, _required(args, name)), at_least, at_most)


def _integer_or_none(
    args: dict[str, Any], name: str, *, at_least: int | None, at_most: int | None
) -> int | None:
    """An integer inside its bounds where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _bounded(name, _integer_value(name, value), at_least, at_most)


def _flag_or_none(args: dict[str, Any], name: str) -> bool | None:
    """A boolean where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise _wrong_type(name, value, "a boolean")
    return value


def _one_of_value(name: str, value: Any, allowed: Sequence[str]) -> str:
    """A value that must be the name of one of ``allowed``."""
    if not isinstance(value, str):
        raise _wrong_type(name, value, "the name of one of the allowed values")
    if value not in allowed:
        raise _refusal(
            name,
            f"must be one of {', '.join(repr(item) for item in allowed)}, not {value!r}",
            reason="not_one_of",
            allowed=list(allowed),
        )
    return value


def _choice(args: dict[str, Any], name: str, allowed: Sequence[str]) -> str:
    """A required argument that must be one of ``allowed``."""
    return _one_of_value(name, _required(args, name), allowed)


def _one_of(args: dict[str, Any], name: str, allowed: Sequence[str], *, default: str) -> str:
    """An argument that must be one of ``allowed``: ``default`` when it is left out or is
    ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    return _one_of_value(name, value, allowed)


def _one_of_or_none(args: dict[str, Any], name: str, allowed: Sequence[str]) -> str | None:
    """One of ``allowed`` where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _one_of_value(name, value, allowed)


def _member_or_none[E: Enum](args: dict[str, Any], name: str, members: type[E]) -> E | None:
    """The member of ``members`` the argument ``name`` names: ``None`` when it is not sent.
    What comes back is the enumeration's own member, which is what the gateway reads."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _wrong_type(name, value, "the name of one of the allowed values")
    try:
        return members(value)
    except ValueError:
        allowed = [member.value for member in members]
        raise _refusal(
            name,
            f"must be one of: {', '.join(allowed)}; {value!r} is not",
            reason="not_one_of",
            allowed=allowed,
        ) from None


def _object(args: dict[str, Any], name: str) -> dict[str, Any] | None:
    """An object argument: ``None`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _wrong_type(name, value, "an object")
    return value


def _required_object(args: dict[str, Any], name: str) -> dict[str, Any]:
    """An object argument the call cannot do without."""
    value = _required(args, name)
    if not isinstance(value, dict):
        raise _wrong_type(name, value, "an object")
    return value


def _names(args: dict[str, Any], name: str) -> tuple[str, ...]:
    """A required argument that is a list of non-empty strings: at least one of them, and at
    most :data:`MAX_LIMIT`."""
    value = _required(args, name)
    if not isinstance(value, list):
        raise _wrong_type(name, value, "an array of non-empty strings")
    for item in value:
        if not isinstance(item, str) or not item:
            raise _refusal(
                name, "must hold non-empty strings only", reason="wrong_type", expected="string"
            )
        _text_value(name, item)
    if not value:
        raise _refusal(name, "must hold at least one string", reason="empty")
    if len(value) > MAX_LIMIT:
        raise _refusal(
            name,
            f"must hold at most {MAX_LIMIT} strings, not {len(value)}",
            reason="out_of_range",
            maximum=MAX_LIMIT,
        )
    return tuple(value)


def _reads_a_number(annotation: Any) -> bool:
    """Whether a field a contract annotates with ``annotation`` holds a number: an ``int`` or a
    ``float``, alone, constrained or beside ``None``."""
    return any(part in (int, float) for part in (annotation, *get_args(annotation)))


def _read_as[Model: BaseModel](args: dict[str, Any], name: str, model: type[Model]) -> Model:
    """The object argument ``name``, read as the contract ``model``.

    What the contract refuses is refused as a schema error that names the argument and lists each
    field that is wrong and why, as the discovery and scene tools answer; what was sent is not
    echoed back. A boolean sent for a numeric field is refused first: the contract's models
    read ``true`` as ``1``, where a caller of a tool that sends a boolean for a count or a
    measurement means a flag and has made a mistake.
    """
    value = _required_object(args, name)
    for field, info in model.model_fields.items():
        if isinstance(value.get(field), bool) and _reads_a_number(info.annotation):
            raise _refusal(
                name,
                f"names a boolean for {field!r}, which is a number",
                reason="wrong_type",
                field=field,
                expected="a number",
            )
    try:
        return model.model_validate(value)
    except ValidationError as error:
        errors = [
            {
                "field": ".".join(str(part) for part in item["loc"]) or name,
                "message": str(item["msg"]),
                "type": str(item["type"]),
            }
            for item in error.errors(include_url=False)
        ]
        wrong = "; ".join(f"{item['field']}: {item['message']}" for item in errors)
        raise _refusal(
            name, f"is not a valid {model.__name__}: {wrong}", reason="malformed", errors=errors
        ) from None


# ---------------------------------------------------------------------------
# What no argument may carry, wherever it lies
# ---------------------------------------------------------------------------

_EXHAUSTED = object()


def _inside(container: dict[str, Any] | list[Any] | tuple[Any, ...]) -> Iterator[Any]:
    """What ``container`` holds — the keys and the values of an object, the items of an array —
    given one at a time, so that a large array is never copied to be walked."""
    if isinstance(container, dict):
        return chain(container.keys(), container.values())
    return iter(container)


def _sound(argument: str, value: Any) -> None:
    """Refuse what a JSON message cannot carry, wherever it lies in ``value``.

    A string that cannot be written as UTF-8: a document can carry a lone surrogate as an
    escape, which is plain text until the document is read, and it can be written neither into
    an answer nor into the store. A number that is NaN or infinite, and a whole number too
    large for any float. An array or an object that contains itself, or that is given more than
    once: neither is a tree, and a walk that did not notice could go on without end.

    The walk keeps a stack of its own and recurses not at all. Each array and object is entered
    once at the most, so the work is that of the size of ``value`` and never more, whatever
    ``value`` repeats inside itself.
    """
    seen: set[int] = set()
    walking: list[Iterator[Any]] = [iter((value,))]
    while walking:
        item = next(walking[-1], _EXHAUSTED)
        if item is _EXHAUSTED:
            walking.pop()
        elif isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise _refusal(
                    argument, "holds a string that is not UTF-8 text", reason="not_utf8"
                ) from None
        elif isinstance(item, (dict, list, tuple)):
            if id(item) in seen:
                raise _refusal(
                    argument,
                    "holds an array or an object that contains itself or is given more than once",
                    reason="not_a_tree",
                )
            seen.add(id(item))
            walking.append(_inside(item))
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise _refusal(
                    argument, "holds a number that is NaN or infinite", reason="not_finite"
                )
        elif isinstance(item, int):  # a boolean is an integer to Python, and is a flag here
            try:
                float(item)
            except OverflowError:
                raise _refusal(
                    argument,
                    "holds a whole number too large for any number a float holds",
                    reason="out_of_range",
                ) from None


def _check_arguments(arguments: dict[str, Any]) -> None:
    """Refuse, in every argument that was sent, what no argument may carry."""
    for name, value in arguments.items():
        _sound(name, value)


# ---------------------------------------------------------------------------
# What a kernel is given, and what its answer may hold
# ---------------------------------------------------------------------------


def _taken(axes: int) -> str:
    """What a numeric argument whose arrays nest ``axes`` deep may be, as a message names it."""
    if axes == _NUMBER:
        return "a single number"
    return (
        "a number or a one-dimensional array"
        if axes == _VECTOR
        else "a number or an array of two dimensions"
    )


def _numeric(argument: str, value: Any, *, axes: int) -> Any:
    """A numeric argument of a kernel, as the kernel takes it, or a refusal.

    ``axes`` is how deeply arrays may nest (:data:`_NUMBER`, :data:`_VECTOR` or
    :data:`_TABLE`). A boolean is not a number, alone or in an array; neither is text, however
    numeric it reads. That is the rule of the kernels of the link budget, the sweep, the
    coverage and the Doppler matrix, and is made here the rule of the three kernels that came
    before them, which read a boolean as a number and a numeric string as one. That a number
    is finite and that a whole number fits a float has been seen by :func:`_sound` already; the
    exact shape of an array is the kernel's to judge.
    """
    taken = _taken(axes)
    pending: list[tuple[Any, int]] = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, bool) or not isinstance(item, (int, float, list, tuple)):
            problem = (
                f"must be {taken}, not {_kind(item)}"
                if axes == _NUMBER
                else f"must hold numbers, not {_kind(item)}"
            )
            raise _refusal(argument, problem, reason="wrong_type", expected=taken)
        if isinstance(item, (list, tuple)):
            if depth == axes:
                nested = "an array" if axes == _NUMBER else "an array nested more deeply"
                raise _refusal(
                    argument,
                    f"must be {taken}, not {nested}",
                    reason="wrong_type",
                    expected=taken,
                )
            pending.extend((child, depth + 1) for child in item)
    return value


def _read_numbers(
    arguments: dict[str, Any], groups: Sequence[tuple[int, Sequence[str], Sequence[str]]]
) -> dict[str, Any]:
    """The numeric arguments of a kernel, by name, as the kernel takes them.

    A required argument that is missing is refused. An optional one that was sent is read, and
    one that was not is left out, for the kernel's own default to stand. What comes back is
    handed to the kernel by name.
    """
    read: dict[str, Any] = {}
    for axes, required, optional in groups:
        for name in required:
            read[name] = _numeric(name, _required(arguments, name), axes=axes)
        for name in optional:
            if arguments.get(name) is not None:
                read[name] = _numeric(name, arguments[name], axes=axes)
    return read


def _rows(arguments: dict[str, Any], name: str) -> int:
    """How many rows the array argument ``name`` holds; one where a number stands for every
    row, or none where it holds none."""
    value = arguments.get(name)
    return len(value) if isinstance(value, (list, tuple)) else 1


def _cells(arguments: dict[str, Any], name: str) -> tuple[int, int]:
    """The rows and the columns of the array argument ``name`` as it stands: one column for a
    row of numbers, and one of each for a number."""
    value = arguments.get(name)
    rows = _rows(arguments, name)
    first = value[0] if isinstance(value, (list, tuple)) and value else None
    return rows, len(first) if isinstance(first, (list, tuple)) else 1


def _fits(
    argument: str,
    cells: int,
    values_per_cell: int,
    what: str,
    *,
    advice: str | None = None,
    **sizes: int,
) -> None:
    """Refuse a call whose answer would hold more values than :data:`MAX_ANSWER_VALUES`.

    ``cells`` is how many things the answer describes and ``values_per_cell`` how many values
    it holds for each; ``sizes`` names the counts the cells are made of, and ``advice`` says
    what to send at the most where that is not a number of ``what``.
    """
    values = cells * values_per_cell
    if values <= MAX_ANSWER_VALUES:
        return
    raise _refusal(
        argument,
        f"names {cells} {what}, and the answer would hold {values} values:"
        f" gpu_compute_kernel answers with at most {MAX_ANSWER_VALUES} values over all its"
        f" arrays, so send at most {advice or f'{MAX_ANSWER_VALUES // values_per_cell} {what}'}",
        reason="too_large",
        maximum=MAX_ANSWER_VALUES // values_per_cell,
        values=values,
        **sizes,
    )


def _listed(value: Any) -> Any:
    """A number or an array of a kernel's answer as JSON carries it: an array as lists nested as
    its axes.

    A number that is NaN or infinite is written ``null``, since JSON has no other way to write
    no number, whether it stands alone or inside an array. A kernel writes one where a segment
    misses a box and where no band is shared. Inputs that overflow a float make more of them: a
    sweep taken about a mean too large leaves its own statistics infinite or not a number, and
    a statistic is written ``null`` as an entry of an array is.
    """
    if isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
        return None
    if not isinstance(value, np.ndarray):
        return value
    if value.dtype.kind == "f" and not bool(np.isfinite(value).all()):
        kept: Any = value.astype(object)
        kept[~np.isfinite(value)] = None
        return kept.tolist()
    return value.tolist()


def _document(result: Any) -> dict[str, Any]:
    """A kernel's answer as JSON carries it: each field of the result by the name its contract
    gives it."""
    return {
        field.name: _listed(getattr(result, field.name)) for field in dataclasses.fields(result)
    }


def _backend(name: str | None) -> ComputeBackend:
    """The compute backend ``name`` names, resolved as every kernel resolves it: the host's own
    where none is named.

    One that is named and is not there is refused (503) and is never stood in for: a call that
    names ``cuda`` is held to CUDA, and one that names ``torch_cpu`` to PyTorch, whatever this
    host has.
    """
    if name is None:
        return resolve_backend()
    if name == "cuda":
        return resolve_backend(require_cuda=True)
    resolved = resolve_backend(prefer_cuda=False, allow_torch_cpu=name == "torch_cpu")
    if name == "torch_cpu" and resolved.backend_kind != "torch_cpu":
        raise EngineUnavailableError(
            "The 'torch_cpu' compute backend computes with PyTorch, which this host cannot"
            " import, so it cannot compute",
            details={
                "backend_kind": "torch_cpu",
                "fallback_reason": resolved.fallback_reason,
            },
        )
    return resolved


# ---------------------------------------------------------------------------
# What the tools are adapters of
# ---------------------------------------------------------------------------


def _service(ctx: McpContext) -> GatewayService:
    """The gateway of this call, typed: a context holds it without a type of its own."""
    service: GatewayService = ctx.service
    return service


def _dump(model: BaseModel) -> dict[str, Any]:
    """A contract's answer as its own API writes it."""
    return model.model_dump(mode="json")


def _limit(args: dict[str, Any]) -> int:
    """How many entries a listing or a page holds: the first 50 where the caller names none."""
    return _integer(args, "limit", default=_DEFAULT_LIMIT, at_least=1, at_most=MAX_LIMIT)


def _given[E](value: E | None, name: str) -> E:
    """An argument the action cannot do without: the refusal names it where it was not sent."""
    if value is None:
        raise _refusal(name, "is required", reason="missing_argument")
    return value


def _visible_run(ctx: McpContext, run_id: str | None) -> str:
    """The run an action that reads one cannot do without, read as its caller may read it.

    A run of anybody else's is not found (404), exactly as an unknown one is not, so the answer
    never says whose it is. An Administrator reads any run.
    """
    return _service(ctx).twin_analyses.visible_run(ctx.actor, _given(run_id, "run_id")).run_id


def _manage_run(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The runs, jobs and experiments the caller may see, a run read or exported, or the job
    that reproduces one; the gateway does the work."""
    action = _choice(args, "action", _RUN_ACTIONS)
    _check_arguments(args)
    service = _service(ctx)
    analyses = service.twin_analyses
    # Every argument is read first, so that one that is wrong is refused before any run, job or
    # trace is looked for.
    run_id = _text_or_none(args, "run_id")
    job_id, trace_id = _text_or_none(args, "job_id"), _text_or_none(args, "trace_id")
    limit, before = _limit(args), _text_or_none(args, "before")
    status = _member_or_none(args, "status", JobStatus)
    window_ms = _window(args)
    from_idx = _integer(args, "from_idx", default=0, at_least=0, at_most=_MAX_INT64)
    window_idx = _integer_or_none(args, "window_idx", at_least=0, at_most=_MAX_INT64)
    node_id = _text_or_none(args, "node_id")
    fmt = _one_of(args, "format", _FORMATS, default=_DEFAULT_FORMAT)
    frames = _integer(
        args,
        "limit_frames",
        default=_DEFAULT_EXPORT_FRAMES,
        at_least=1,
        at_most=MAX_EXPORT_FRAMES,
    )
    mode, host = (
        _member_or_none(args, "replay_mode", ReplayMode),
        _text_or_none(args, "submitted_host"),
    )
    key = _text_or_none(args, "idempotency_key")

    if action == "list_runs":
        runs = listings.list_runs(service.store, ctx.actor, limit=limit, before=before)
        return {"runs": [_dump(run) for run in runs]}
    if action == "list_jobs":
        jobs = listings.list_jobs(
            service.store,
            ctx.actor,
            status=status,
            limit=limit,
            before=before,
        )
        return {"jobs": [_dump(job) for job in jobs]}
    if action == "list_experiments":
        experiments = listings.list_experiments(
            service.store, ctx.actor, limit=limit, before=before
        )
        return {"experiments": [_dump(experiment) for experiment in experiments]}
    if action == "get_run":
        return _dump(service.get_run(_visible_run(ctx, run_id)))
    if action == "get_metrics":
        return _dump(service.get_run_metrics(_visible_run(ctx, run_id)))
    if action == "export_run":
        document = analyses.export_run(
            ctx.actor, _visible_run(ctx, run_id), fmt, limit_frames=frames
        )
        # The text travels as a string inside JSON, where nothing can be cut without spoiling the
        # document and its digest: one too large for the tool or for the caller's own context
        # budget is refused, measured as it is sent, and the caller names fewer windows.
        answer = _dump(document)
        size = len(strict_json_text(answer).encode("utf-8"))
        most = min(MAX_EXPORT_BYTES, ctx.max_response_bytes)
        if size > most:
            how = (
                "send fewer windows"
                if frames > 1
                else "one window alone is too large for this tool, so read the run a page at a"
                " time with playback_frames"
            )
            raise _refusal(
                "limit_frames",
                f"asks for {frames} windows, whose export takes {size} bytes as it is sent,"
                f" and manage_run answers with at most {most}: {how}",
                reason="export_too_large",
                maximum=most,
                bytes=size,
                limit_frames=frames,
            )
        return answer
    if action == "reproduce":
        request = (
            None
            if mode is None and host is None
            else ReproduceRequest(
                replay_mode=mode or _DEFAULT_REPRODUCE.replay_mode,
                submitted_host=host or _DEFAULT_REPRODUCE.submitted_host,
            )
        )
        return _dump(
            service.reproduce(
                _visible_run(ctx, run_id),
                request,
                key,
                actor=ctx.actor,
            )
        )
    if action == "playback_meta":
        return _dump(
            analyses.playback_meta(ctx.actor, _visible_run(ctx, run_id), window_ms=window_ms)
        )
    if action == "playback_frames":
        page = analyses.playback_frames(
            ctx.actor,
            _visible_run(ctx, run_id),
            from_idx=from_idx,
            limit=limit,
            window_ms=window_ms,
        )
        return _dump(page)
    if action == "playback_detail":
        detail = analyses.playback_detail(
            ctx.actor,
            _visible_run(ctx, run_id),
            window_idx=_given(window_idx, "window_idx"),
            node_id=_given(node_id, "node_id"),
            window_ms=window_ms,
        )
        return _dump(detail)
    if run_id is not None:
        analyses.visible_run(ctx.actor, run_id)
    # A job and a trace are read as the caller may read them by the gateway itself, and are
    # not found for anybody else. The records come oldest first, and a page is their start.
    records = service.pipeline_events(ctx.actor, job_id=job_id, run_id=run_id, trace_id=trace_id)
    return {"events": [_dump(event) for event in records[:limit]]}


def _window(args: dict[str, Any]) -> int | None:
    """The length of the windows a run is folded into where the caller names one."""
    return _integer_or_none(args, "window_ms", at_least=1, at_most=MAX_WINDOW_MS)


def _field_of_the_caller(ctx: McpContext, field_id: str) -> None:
    """Refuse with a 404 unless the caller may read the venue a kept coverage field was computed
    over.

    The gateway keeps the fields it computed for every caller alike, and its own route for a
    difference between two of them asks nobody who is reading. A field names the venue it was
    computed over, and that venue is read here as its caller may read it: a field of a venue
    they may not is not found, in the words that an unknown field is not found in.
    """
    service = _service(ctx)
    field = service.twin_analyses.coverage.field_of(field_id)
    if field is not None and service.twin_store.list_venues(
        venue_id=field.venue_id, requester_user_id=ctx.actor.user_id, is_admin=ctx.actor.is_admin
    ):
        return
    raise ResourceNotFoundError(
        f"coverage field field_id={field_id!r} is not registered", details={"field_id": field_id}
    )


def _run_analysis(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """One of the analyses the gateway makes of runs and of a twin; the gateway does the work."""
    action = _choice(args, "action", _ANALYSIS_ACTIONS)
    _check_arguments(args)
    analyses = _service(ctx).twin_analyses
    if action == "coverage_delta":
        request = _read_as(args, "request", CoverageDeltaRequest)
        _field_of_the_caller(ctx, request.current_field_id)
        _field_of_the_caller(ctx, request.baseline_field_id)
        return _dump(analyses.coverage_delta(request))
    if action == "correlation":
        run_id = _text_or_none(args, "run_id")
        baseline = _text_or_none(args, "baseline_run_id")
        metric = _text_or_none(args, "metric") or _DEFAULT_METRIC
        node_id = _text_or_none(args, "node_id")
        window_idx = _integer_or_none(args, "window_idx", at_least=0, at_most=_MAX_INT64)
        for named in (run_id, baseline):
            if named is not None:
                analyses.visible_run(ctx.actor, named)
        return _dump(
            analyses.correlation(
                ctx.actor,
                _given(run_id, "run_id"),
                metric=metric,
                node_id=node_id,
                window_idx=window_idx,
                baseline_run_id=baseline,
            )
        )
    if action == "recommend_stations":
        recommendation = _read_as(args, "request", StationRecommendationRequest)
        return _dump(analyses.recommend_stations(ctx.actor, recommendation))
    dictionary = _dump(analyses.data_dictionary())
    sources: list[dict[str, Any]] = dictionary["sources"]
    fields: list[dict[str, Any]] = dictionary["fields"]
    source = _text_or_none(args, "source")
    if source is not None:
        if source not in {item["source_id"] for item in sources}:
            raise ResourceNotFoundError(
                f"the data dictionary has no source {source!r}",
                details={"source": source, "known": [item["source_id"] for item in sources]},
            )
        fields = [field for field in fields if field["source_id"] == source]
    # The dictionary holds more fields than one answer carries, so they are read a page at a
    # time, and the page says how many the choice holds.
    offset = _integer(args, "offset", default=0, at_least=0, at_most=_MAX_INT64)
    page = _integer(args, "limit", default=MAX_LIMIT, at_least=1, at_most=MAX_LIMIT)
    return {
        **dictionary,
        "sources": sources,
        "fields": fields[offset : offset + page],
        "field_count": len(fields),
        "offset": offset,
    }


def _benchmark_input(args: dict[str, Any]) -> AlgorithmBenchmarkInput:
    """What an algorithm is run on: an empty input, which names no run, venue or dataset, where
    the argument ``inputs`` is not sent."""
    inputs = (
        AlgorithmBenchmarkInput()
        if _sent(args, "inputs") is None
        else _read_as(args, "inputs", AlgorithmBenchmarkInput)
    )
    # A seed is held to the largest integer of 64 bits, as every seed a tool of this server takes
    # is: it is the seed the store keeps, and no tool answers with a larger one.
    if inputs.seed > _MAX_INT64:
        raise _refusal(
            "inputs",
            "names a seed that no integer of 64 bits holds",
            reason="out_of_range",
            field="seed",
            maximum=_MAX_INT64,
        )
    _dataset_named(inputs)
    return inputs


def _is_a_name(text: str) -> bool:
    """Whether ``text`` can be the name of an asset or of a version: not empty, and holding no
    whitespace, no slash or backslash, no ``..`` and no ``://``."""
    if not text or any(character.isspace() for character in text):
        return False
    return not any(part in text for part in _NOT_IN_A_NAME)


def _dataset_named(inputs: AlgorithmBenchmarkInput) -> None:
    """Refuse a dataset named by what is no name of one, and a digest given for no dataset.

    A dataset is named by the digest of an archived curve asset or as ``<asset_id>@<version>``.
    The platform reads the name only where an algorithm sets its model beside an archived curve,
    answers a name of another shape with the status of an internal error, and does not so much
    as look at it for an algorithm that reads no dataset. The name is judged here, before any
    algorithm runs, so that the same name is not refused for one algorithm and silently taken
    for another.
    """
    named, digest = inputs.dataset_uri, inputs.dataset_sha256
    if named is None:
        if digest is not None:
            raise _refusal(
                "inputs",
                "names the digest of a dataset and names no dataset",
                reason="missing_argument",
                field="dataset_uri",
            )
        return
    if _DIGEST.fullmatch(named):
        return
    asset_id, at, version = named.partition("@")
    if not at or not _is_a_name(asset_id) or not _is_a_name(version):
        raise _refusal(
            "inputs",
            f"names a dataset as {named!r}, which is neither the digest of an archived curve"
            " asset nor <asset_id>@<version>",
            reason="not_a_dataset_name",
            field="dataset_uri",
        )


def _dataset_of_the_caller(ctx: McpContext, inputs: AlgorithmBenchmarkInput) -> None:
    """Refuse with a 404 unless the archived curve asset the dataset names is one the caller may
    read.

    The platform looks for the asset only where an algorithm sets its model beside an archived
    curve, so an algorithm that reads no dataset runs on the name of an asset that is unknown or
    another user's. The asset is looked for here among those the caller may see, before any
    algorithm runs, and is not found in the words the platform uses: a name is answered the same
    way whatever the algorithm, and an asset of anybody else's is not told from an unknown one.
    """
    named = inputs.dataset_uri
    if named is None:
        return
    visible = _service(ctx).list_assets(ctx.actor)
    if "@" in named:
        asset_id, _, version = named.partition("@")
        found = any(record.asset_id == asset_id and record.version == version for record in visible)
    else:
        # As the platform reads it: where a digest is given beside the name, that is the one.
        digest = inputs.dataset_sha256 or named
        found = any(record.sha256 == digest for record in visible)
    if not found:
        raise ResourceNotFoundError(
            f"no archived curve asset is named {named!r}",
            details={"dataset_uri": named, "reason": "unknown_dataset"},
        )


def _benchmarked(compute: Callable[[], Any]) -> Any:
    """What ``compute`` answers, with one refusal of the platform answered as the caller's.

    A dataset named by its asset and version, together with a digest that is not the one the
    asset was registered with, is refused by the platform under the code of an internal error
    (500), although nothing is wrong but the request. It is answered here as a 400 that names
    the argument, and nothing else the platform raises is touched.
    """
    try:
        return compute()
    except WsimError as error:
        if error.details.get("reason") == "digest_mismatch" and "dataset_uri" in error.details:
            raise _refusal(
                "inputs",
                "names the digest of an archived curve asset that is not the one the asset"
                " was registered with",
                reason="digest_mismatch",
                field="dataset_sha256",
                dataset_uri=error.details.get("dataset_uri"),
                sha256=error.details.get("sha256"),
            ) from error
        raise


def _algorithm_lab(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The algorithms the platform benchmarks, one of them run, or several on one input; the
    gateway does the work."""
    action = _choice(args, "action", _LAB_ACTIONS)
    _check_arguments(args)
    analyses = _service(ctx).twin_analyses
    if action == "list":
        return {"algorithms": [_dump(summary) for summary in analyses.algorithms_list()]}
    params = _object(args, "params") or {}
    if action == "run":
        algorithm_id = _required_text(args, "algorithm_id")
        inputs = _benchmark_input(args)
        _dataset_of_the_caller(ctx, inputs)
        return {
            "result": _dump(
                _benchmarked(
                    lambda: analyses.run_algorithm(ctx.actor, algorithm_id, inputs, params)
                )
            )
        }
    algorithm_ids = _names(args, "algorithm_ids")
    inputs = _benchmark_input(args)
    _dataset_of_the_caller(ctx, inputs)
    compared = _benchmarked(
        lambda: analyses.compare_algorithms(ctx.actor, algorithm_ids, inputs, params)
    )
    return {"results": [_dump(result) for result in compared]}


def _operation(args: dict[str, Any], kernel: str) -> str | None:
    """Which thing a kernel that computes several of them computes: ``None`` for a kernel that
    computes one."""
    names = _OPERATIONS.get(kernel)
    if names is None:
        if _sent(args, "operation") is not None:
            raise _refusal(
                "operation",
                f"is not an argument of the kernel {kernel!r}, which computes one thing",
                reason="not_one_of",
                allowed=[],
            )
        return None
    if _sent(args, "operation") is None:
        listed = ", ".join(repr(item) for item in names)
        raise _refusal(
            "operation",
            f"is required for the kernel {kernel!r}: one of {listed}",
            reason="missing_argument",
            allowed=list(names),
        )
    return _choice(args, "operation", names)


def _link_budget(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """The budget of every link: six arrays of one value per link."""
    _fits("distance_m", max(_rows(arguments, name) for name in _LINK_ARGUMENTS), 6, "links")
    given = _read_numbers(arguments, _LINK_GROUPS)
    return (
        _document(compute_link_budget_batch(**given, compute_backend=backend)),
        _backend(backend).backend_kind,
    )


def _monte_carlo(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """The sweep: the SINR of every trial, one value per trial, and what the trials say."""
    given = _read_numbers(arguments, _SWEEP_GROUPS)
    trials = _integer(
        arguments, "num_trials", default=_DEFAULT_TRIALS, at_least=1, at_most=MAX_ANSWER_VALUES
    )
    seed = _integer(arguments, "seed", default=_DEFAULT_SEED, at_least=0, at_most=_MAX_INT64)
    return (
        _document(
            run_monte_carlo_sweep(**given, num_trials=trials, seed=seed, compute_backend=backend)
        ),
        _backend(backend).backend_kind,
    )


def _coverage(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """What every point of a grid receives: the grid and three arrays of one value per point."""
    points, stations = _rows(arguments, "grid_xy_m"), _rows(arguments, "station_pos_m")
    _fits("grid_xy_m", points, 5, "grid points")
    if stations > MAX_STATIONS:
        raise _refusal(
            "station_pos_m",
            f"names {stations} stations, and gpu_compute_kernel hears at most {MAX_STATIONS}",
            reason="too_large",
            maximum=MAX_STATIONS,
            stations=stations,
        )
    given = _read_numbers(arguments, _COVERAGE_GROUPS)
    return (
        _document(compute_coverage_batch(**given, compute_backend=backend)),
        _backend(backend).backend_kind,
    )


def _doppler(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """The Doppler matrix: four arrays of one value per transmitter and receiver."""
    transmitters, receivers = _rows(arguments, "tx_pos_m"), _rows(arguments, "rx_pos_m")
    _fits(
        "tx_pos_m",
        transmitters * receivers,
        4,
        "transmitter-receiver pairs",
        transmitters=transmitters,
        receivers=receivers,
    )
    given = _read_numbers(arguments, _DOPPLER_GROUPS)
    return (
        _document(compute_doppler_matrix(**given, compute_backend=backend)),
        _backend(backend).backend_kind,
    )


def _coupling(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """One of the four things the coupling kernel computes, as ``operation`` names it.

    This kernel takes the compute backend already resolved. It is resolved here as every kernel
    resolves it, once the arguments have been read: an argument at fault is refused (400) before
    a compute backend that is not there is (503).
    """
    if operation == "pairwise_geometry":
        sources, receivers = (
            _rows(arguments, "source_positions_m"),
            _rows(arguments, "receiver_positions_m"),
        )
        _fits(
            "source_positions_m",
            sources * receivers,
            4,
            "source-receiver pairs",
            sources=sources,
            receivers=receivers,
        )
        given = _read_numbers(arguments, _GEOMETRY_GROUPS)
        resolved = _backend(backend)
        return (
            _document(pairwise_geometry(**given, backend=resolved)),
            resolved.backend_kind,
        )
    if operation == "band_overlap":
        sources, receivers = _rows(arguments, "src_centers_hz"), _rows(arguments, "dst_centers_hz")
        _fits(
            "src_centers_hz",
            sources * receivers,
            4,
            "source-receiver pairs",
            sources=sources,
            receivers=receivers,
        )
        given = _read_numbers(arguments, _OVERLAP_GROUPS)
        resolved = _backend(backend)
        return (
            _document(compute_band_overlap(**given, backend=resolved)),
            resolved.backend_kind,
        )
    sources, receivers = _cells(arguments, "coupling_db")
    _fits(
        "coupling_db",
        sources * receivers,
        1,
        "source-receiver pairs",
        sources=sources,
        receivers=receivers,
    )
    if operation == "in_band_power":
        given = _read_numbers(arguments, _POWER_GROUPS)
        resolved = _backend(backend)
        power = _listed(compute_in_band_power_dbm(**given, backend=resolved))
        return {"power_dbm": power}, resolved.backend_kind
    given = _read_numbers(arguments, _PRUNE_GROUPS)
    resolved = _backend(backend)
    keep = _listed(coupling_prune_mask(**given, backend=resolved))
    return {"keep": keep}, resolved.backend_kind


def _ray_aabb(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """Where every segment meets every box: a yes-or-no array and two of fractions, one entry
    per segment and box."""
    boxes = _required_object(arguments, "aabbs")
    segments = _rows(arguments, "ray_starts_m")
    count = max(_rows(boxes, "min_m"), _rows(boxes, "max_m"))
    _fits(
        "ray_starts_m",
        segments * count,
        3,
        "segment-box pairs",
        segments=segments,
        boxes=count,
    )
    given = _read_numbers(arguments, _RAY_GROUPS)
    corners = AabbArrays(
        min_m=_numeric("aabbs.min_m", _required(boxes, "min_m"), axes=_TABLE),
        max_m=_numeric("aabbs.max_m", _required(boxes, "max_m"), axes=_TABLE),
    )
    resolved = _backend(backend)
    met = intersect_rays_aabbs(**given, aabbs=corners, backend=resolved)
    return _document(met), resolved.backend_kind


def _orbit_visibility(
    arguments: dict[str, Any], operation: str | None, backend: str | None
) -> tuple[dict[str, Any], str]:
    """One of the three things the orbit kernel computes, as ``operation`` names it.

    Like the coupling kernel it takes the compute backend already resolved, which is resolved
    once its arguments have been read.
    """
    if operation == "walker_positions":
        orbits = _required_object(arguments, "orbits")
        _fits("orbits", max(_rows(orbits, name) for name in _ORBIT_COLUMNS), 6, "satellites")
        columns = {
            name: _numeric(f"orbits.{name}", _required(orbits, name), axes=_VECTOR)
            for name in _ORBIT_COLUMNS
        }
        moment = _numeric("sim_time_s", _required(arguments, "sim_time_s"), axes=_NUMBER)
        resolved = _backend(backend)
        position, velocity = compute_walker_positions(
            OrbitArrays(**columns), moment, backend=resolved
        )
        return {
            "positions_m": _listed(position),
            "velocities_mps": _listed(velocity),
        }, resolved.backend_kind
    if operation == "visibility_matrix":
        places, satellites = (
            _rows(arguments, "ground_positions_m"),
            _rows(arguments, "satellite_positions_m"),
        )
        _fits(
            "ground_positions_m",
            places * satellites,
            3,
            "ground-satellite pairs",
            places=places,
            satellites=satellites,
        )
        given = _read_numbers(arguments, _SIGHT_GROUPS)
        resolved = _backend(backend)
        return (
            _document(compute_visibility_matrix(**given, backend=resolved)),
            resolved.backend_kind,
        )
    satellites = _rows(arguments, "positions_m")
    _fits(
        "positions_m",
        satellites * satellites,
        1,
        "pairs of satellites",
        advice=f"{isqrt(MAX_ANSWER_VALUES)} satellites",
        satellites=satellites,
    )
    given = _read_numbers(arguments, _PAIRS_GROUPS)
    resolved = _backend(backend)
    clear = _listed(compute_inter_satellite_los(**given, backend=resolved))
    return {"clear_los": clear}, resolved.backend_kind


#: What computes for each kernel, by the name a call gives it: the arguments, the operation
#: where the kernel computes several things, and the name of the compute backend.
_COMPUTE: dict[
    str, Callable[[dict[str, Any], str | None, str | None], tuple[dict[str, Any], str]]
] = {
    "link_budget": _link_budget,
    "monte_carlo": _monte_carlo,
    "coverage": _coverage,
    "doppler": _doppler,
    "coupling": _coupling,
    "ray_aabb": _ray_aabb,
    "orbit_visibility": _orbit_visibility,
}


def _gpu_compute_kernel(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """One compute kernel over the arrays the caller sent, on the compute backend the caller
    named; the kernel does the work and its own refusals are passed on."""
    kernel = _choice(args, "kernel", _KERNELS)
    _check_arguments(args)
    backend = _one_of_or_none(args, "compute_backend", _BACKENDS)
    operation = _operation(args, kernel)
    with acquire_host_gpu_lease(active=(backend == "cuda")):
        computed, computed_on = _COMPUTE[kernel](args, operation, backend)
    return {"compute_backend": computed_on, **computed}


def _administrator(ctx: McpContext, changing: str | None) -> None:
    """Refuse, with the 403 of the gateway's administrator routes, unless the caller is an
    Administrator.

    ``changing`` names the audit action of a route that changes something. A refused attempt to
    change is written down before it is refused, since who tried to pause the queue matters as
    much as who did; a read is refused and not written down.
    """
    if ctx.actor.is_admin:
        return
    if changing is not None:
        _service(ctx).record_audit(
            ctx.actor.user_id,
            changing,
            identity.OUTCOME_FAILURE,
            {"reason": "administrator_required"},
        )
    raise ForbiddenError(_ADMIN_ONLY, details={"reason": "administrator_required"})


def _manage_scheduler(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The job scheduler as it stands, a change to it, or its diagnostic job; an Administrator's
    alone, and the gateway does the work."""
    action = _choice(args, "action", _SCHEDULER_ACTIONS)
    _administrator(ctx, None if action == "status" else _SCHEDULER_AUDIT[action])
    _check_arguments(args)
    service = _service(ctx)
    # Both arguments are read whichever the action is, so that one that is wrong is refused
    # before anything is read or changed.
    workers = _integer_or_none(args, "max_job_workers", at_least=1, at_most=MAX_JOB_WORKERS)
    paused = _flag_or_none(args, "paused")
    if action == "status":
        return _dump(service.scheduler_status())
    if action == "control":
        if workers is None and paused is None:
            raise _refusal(
                "max_job_workers",
                "or 'paused' is required: a control of the scheduler names at least one of them",
                reason="missing_argument",
                missing=["max_job_workers", "paused"],
            )
        return _dump(
            service.control_scheduler(
                ctx.actor, SchedulerControlPatch(max_job_workers=workers, paused=paused)
            )
        )
    return _dump(service.diagnostic_step(ctx.actor))


def _manage_gpu_host(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """What the compute host is and holds; the gateway does the work."""
    action = _choice(args, "action", _HOST_ACTIONS)
    _check_arguments(args)
    service = _service(ctx)
    if action == "health":
        return _dump(service.health())
    if action == "host_status":
        return _dump(service.host_status())
    if action == "engine_backends":
        return {"backends": [_dump(backend) for backend in service.engine_backends()]}
    if action == "capabilities":
        return _dump(service.capabilities())
    if action == "list_presets":
        return {"presets": [_dump(preset) for preset in service.list_presets()]}
    return {"constellations": [_dump(summary) for summary in list_constellations()]}


# ---------------------------------------------------------------------------
# The tools as a client sees them
# ---------------------------------------------------------------------------


def _schema(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    """The input schema of a tool: an object of ``properties``, of which ``required`` must be
    sent."""
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = list(required)
    return schema


def _property(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, **rules}


def _numbers(description: str, *, table: bool = False, number: bool = False) -> dict[str, Any]:
    """A numeric argument of a kernel: an array of numbers, or of arrays of three where
    ``table``, which may also be one number for every entry where ``number``."""
    item: dict[str, Any] = (
        {"type": "array", "items": {"type": "number"}} if table else {"type": "number"}
    )
    kind: Any = ["number", "array"] if number else "array"
    return {"type": kind, "items": item, "description": description}


def _any_numbers(description: str) -> dict[str, Any]:
    """A numeric argument that two kernels take in two shapes: a number, an array of numbers, or
    an array of arrays of them."""
    return {
        "type": ["number", "array"],
        "items": {"oneOf": [{"type": "number"}, {"type": "array", "items": {"type": "number"}}]},
        "description": description,
    }


def _member_property(
    description: str, members: type[Enum], *, default: Enum | None = None
) -> dict[str, Any]:
    rules: dict[str, Any] = {"enum": [member.value for member in members]}
    if default is not None:
        rules["default"] = default.value
    return {"type": "string", "description": description, **rules}


def register_exec_gpu_tools(server: McpServer) -> None:
    """Register the six tools of execution, analysis, GPU compute and administration on
    ``server``.

    Each is registered under its own name. The server keeps a copy of every input schema, and
    the schemas are made here for the server being registered, so two servers share nothing.
    Three of the six change nothing and say so: ``run_analysis`` does not, since a refused
    recommendation is written to the audit records, and neither does ``manage_run``, since it
    submits a job, nor ``manage_scheduler``.
    """
    links = " A number stands for every link, or send one entry per link."
    stations = " A number stands for every station, or send one entry per station."
    kernel_arguments: dict[str, Any] = {
        "kernel": {
            "type": "string",
            "description": "What is computed: one compute kernel of the platform.",
            "enum": list(_KERNELS),
        },
        "operation": {
            "type": "string",
            "description": (
                "Which thing a kernel that computes several of them computes, as the kernel"
                " names its operations. Required for coupling and orbit_visibility; the other"
                " kernels take none."
            ),
            "enum": [operation for operations in _OPERATIONS.values() for operation in operations],
        },
        "compute_backend": {
            "type": "string",
            "description": (
                "The compute backend that computes. Left out, it is the host's own: cuda where"
                " the host has NVIDIA CUDA, and numpy elsewhere. A compute backend that is"
                " named and is not on this host is refused (503 ENGINE_UNAVAILABLE) and is"
                " never replaced by another."
            ),
            "enum": list(_BACKENDS),
        },
        # -- link_budget
        "distance_m": _any_numbers(
            "link_budget: the distance between the two ends of each link, in metres, strictly"
            f" positive.{links} A call holds at most {MAX_ANSWER_VALUES // 6} links."
            " coupling, prune_mask: how far each source is from each receiver, in metres, as one"
            " row per source of one entry per receiver."
        ),
        "freq_hz": _numbers(
            "link_budget: the frequency of each link, in hertz, strictly positive." + links,
            number=True,
        ),
        "tx_power_dbm": _numbers(
            "link_budget: the power each link sends with, in dBm." + links, number=True
        ),
        "tx_gain_db": _numbers(
            "link_budget: the gain of the antenna each link sends with, in dB; none where left"
            " out." + links,
            number=True,
        ),
        "rx_gain_db": _any_numbers(
            "link_budget: the gain of the antenna each link receives with, in dB; none where left"
            f" out.{links}"
            " coupling, in_band_power and prune_mask: the gain of each receiver's antenna towards"
            " each source, in dB, as one row per source of one entry per receiver."
        ),
        "bandwidth_hz": _numbers(
            "link_budget: how wide the band of each link is, in hertz, strictly positive; 20 MHz"
            f" where left out.{links}"
            " coverage: how wide the band of every station is, a single number in hertz, strictly"
            " positive; 20 MHz where left out.",
            number=True,
        ),
        "noise_figure_db": _numbers(
            "link_budget: the noise figure of the receiver of each link, in dB; 5 where left out."
            f"{links}"
            " coverage: the noise figure of the receiver, a single number in dB; 5 where left out.",
            number=True,
        ),
        "extra_loss_db": _numbers(
            "link_budget: a loss each link has besides the one of its distance, in dB; none where"
            " left out." + links,
            number=True,
        ),
        "interference_dbm": _numbers(
            "link_budget: the power one interferer delivers to the receiver of each link, in dBm."
            " None where left out, and sinr_db is then snr_db." + links,
            number=True,
        ),
        "exponent": _numbers(
            "link_budget: the path loss exponent of each link, at least 1; 2 where left out."
            f"{links}"
            " coverage: the path loss exponent, a single number of at least 1; 3 where left out.",
            number=True,
        ),
        "reference_distance_m": _numbers(
            "link_budget: the distance at which the free-space loss is taken, in metres, strictly"
            " positive; 1 where left out." + links,
            number=True,
        ),
        # -- monte_carlo
        "mean_sinr_db": _property(
            "number", "monte_carlo: the mean SINR of the link the trials are drawn about, in dB."
        ),
        "shadowing_std_db": _property(
            "number", "monte_carlo: the standard deviation of the shadowing of the link, in dB."
        ),
        "num_trials": _property(
            "integer",
            "monte_carlo: how many trials are drawn. Every trial is in the answer, so a call"
            f" draws at most {MAX_ANSWER_VALUES}.",
            minimum=1,
            maximum=MAX_ANSWER_VALUES,
            default=_DEFAULT_TRIALS,
        ),
        "outage_threshold_db": _property(
            "number",
            "monte_carlo: a trial whose SINR is below this, in dB, is an outage; 0 where left out.",
        ),
        "seed": _property(
            "integer",
            "monte_carlo: the seed every trial is drawn from; the same seed gives the same trials."
            " Left out, 42.",
            minimum=0,
            maximum=_MAX_INT64,
            default=_DEFAULT_SEED,
        ),
        # -- coverage
        "grid_xy_m": _numbers(
            "coverage: the points of the grid, each as [x, y] in metres. A call holds at most"
            f" {MAX_ANSWER_VALUES // 5} points.",
            table=True,
        ),
        "station_pos_m": _numbers(
            "coverage: where each station stands, as [x, y, z] in metres; at least one station,"
            f" and at most {MAX_STATIONS}.",
            table=True,
        ),
        "station_tx_power_dbm": _numbers(
            "coverage: the power each station sends with, in dBm." + stations, number=True
        ),
        "station_freq_hz": _numbers(
            "coverage: the frequency each station transmits on, in hertz, strictly positive."
            + stations,
            number=True,
        ),
        "station_tx_gain_db": _numbers(
            "coverage: the gain of each station's antenna, in dB; no gain where left out."
            + stations,
            number=True,
        ),
        "grid_height_m": _property(
            "number",
            "coverage: how high the points of the grid stand, in metres; 1.5 where left out.",
        ),
        # -- doppler
        "tx_pos_m": _numbers(
            "doppler: where each transmitter stands, as [x, y, z] in metres. A call holds at most"
            f" {MAX_ANSWER_VALUES // 4} transmitter-receiver pairs.",
            table=True,
        ),
        "tx_vel_mps": _numbers(
            "doppler: how fast each transmitter moves, as [vx, vy, vz] in metres per second, one"
            " row for every transmitter.",
            table=True,
        ),
        "rx_pos_m": _numbers(
            "doppler: where each receiver stands, as [x, y, z] in metres.", table=True
        ),
        "rx_vel_mps": _numbers(
            "doppler: how fast each receiver moves, as [vx, vy, vz] in metres per second, one row"
            " for every receiver.",
            table=True,
        ),
        "carrier_freq_hz": _property(
            "number", "doppler: the carrier frequency of every pair, in hertz, strictly positive."
        ),
        # -- coupling
        "source_positions_m": _numbers(
            "coupling, pairwise_geometry: where each source stands, as [x, y, z] in metres. A call"
            " holds at most 500 source-receiver pairs.",
            table=True,
        ),
        "receiver_positions_m": _numbers(
            "coupling, pairwise_geometry: where each receiver stands, as [x, y, z] in metres.",
            table=True,
        ),
        "src_centers_hz": _numbers(
            "coupling, band_overlap: the centre of the band each source transmits on, in hertz."
            " A call holds at most 500 source-receiver pairs."
        ),
        "src_bandwidths_hz": _numbers(
            "coupling, band_overlap: how wide the band of each source is, in hertz, not negative;"
            " one entry per source."
        ),
        "dst_centers_hz": _numbers(
            "coupling, band_overlap: the centre of the band each receiver listens on, in hertz."
        ),
        "dst_bandwidths_hz": _numbers(
            "coupling, band_overlap: how wide the band of each receiver is, in hertz, not"
            " negative; one entry per receiver."
        ),
        "tx_psd_dbm_hz": _numbers(
            "coupling, in_band_power and prune_mask: the power each source sends with, per hertz,"
            " in dBm; one entry per source."
        ),
        "coupling_db": _numbers(
            "coupling, in_band_power and prune_mask: the loss from each source to each receiver, in"
            " dB, as one row per source of one entry per receiver. A call holds at most"
            f" {MAX_ANSWER_VALUES} source-receiver pairs.",
            table=True,
        ),
        "overlap_hz": _numbers(
            "coupling, in_band_power and prune_mask: how wide the band each source shares with each"
            " receiver is, in hertz; one row per source of one entry per receiver.",
            table=True,
        ),
        "candidate": _numbers(
            "coupling, prune_mask: which pairs are candidates to be Interference Couplings, 1 where"
            " a pair is one and 0 where it is not; one row per source of one entry per receiver.",
            table=True,
        ),
        "noise_dbm": _numbers(
            "coupling, prune_mask: the noise at each receiver, in dBm; one entry per receiver."
        ),
        "min_i_over_n_db": _property(
            "number",
            "coupling, prune_mask: a pair is kept where its in-band power over the receiver's noise"
            " reaches this, in dB.",
        ),
        "min_rx_interference_dbm": _property(
            "number",
            "coupling, prune_mask: a pair is kept only where its in-band power reaches this floor,"
            " in dBm; no floor where left out.",
        ),
        "max_distance_m": _property(
            "number",
            "coupling, prune_mask: a pair is kept only where it is no farther apart than this, in"
            " metres, not negative; no bound where left out.",
        ),
        # -- ray_aabb
        "ray_starts_m": _numbers(
            "ray_aabb: where each segment starts, as [x, y, z] in metres. A call holds at most"
            f" {MAX_ANSWER_VALUES // 3} segment-box pairs.",
            table=True,
        ),
        "ray_ends_m": _numbers(
            "ray_aabb: where each segment ends, as [x, y, z] in metres; one row for every segment.",
            table=True,
        ),
        "aabbs": {
            "type": "object",
            "description": (
                "ray_aabb: the boxes whose walls lie along the three axes, each as its two corners:"
                " min_m holds the corner on the near side of each box and max_m the one facing it,"
                " each as [x, y, z] in metres, with no coordinate of min_m above the one facing it"
                " in max_m."
            ),
            "properties": {
                "min_m": _numbers(
                    "The near corner of each box, as [x, y, z] in metres.", table=True
                ),
                "max_m": _numbers(
                    "The far corner of each box, as [x, y, z] in metres.", table=True
                ),
            },
            "required": ["min_m", "max_m"],
        },
        # -- orbit_visibility
        "orbits": {
            "type": "object",
            "description": (
                "orbit_visibility, walker_positions: the orbit of each satellite, column by column,"
                f" each column holding one entry per satellite. A call holds at most"
                f" {MAX_ANSWER_VALUES // 6} satellites."
            ),
            "properties": {
                "altitude_m": _numbers(
                    "The altitude of each satellite above the ground, in metres."
                ),
                "inclination_deg": _numbers("The inclination of each orbit, in degrees."),
                "raan_deg": _numbers(
                    "The right ascension of the ascending node of each orbit, in degrees."
                ),
                "phase_deg": _numbers("The phase of each satellite at the start, in degrees."),
            },
            "required": list(_ORBIT_COLUMNS),
        },
        "sim_time_s": _property(
            "number",
            "orbit_visibility, walker_positions: the instant the satellites are placed at.",
        ),
        "ground_positions_m": _numbers(
            "orbit_visibility, visibility_matrix: where each place on the ground stands, as"
            " [x, y, z] in metres in the frame fixed to the Earth. A call holds at most"
            f" {MAX_ANSWER_VALUES // 3} ground-satellite pairs.",
            table=True,
        ),
        "satellite_positions_m": _numbers(
            "orbit_visibility, visibility_matrix: where each satellite stands, as [x, y, z] in"
            " metres in the frame fixed to the Earth.",
            table=True,
        ),
        "min_elevation_deg": _property(
            "number",
            "orbit_visibility, visibility_matrix: a satellite is in sight where it stands at least"
            " this far above the horizon, in degrees; 0 where left out.",
        ),
        "positions_m": _numbers(
            "orbit_visibility, inter_satellite_los: where each satellite stands, as [x, y, z] in"
            " metres in the frame fixed to the Earth. A call holds at most"
            f" {isqrt(MAX_ANSWER_VALUES)} satellites.",
            table=True,
        ),
    }

    server.register_tool(
        ToolSpec(
            name="manage_run",
            description=(
                "Read what the signed-in user's jobs made, and run a run again. list_runs,"
                " list_jobs and list_experiments list what the user may see, newest first, an"
                " Administrator's being the whole host's; get_run and get_metrics read one run, its"
                " manifest and its metrics with the reports of its analyzers; playback_meta,"
                " playback_frames and playback_detail read a run for its playback in the three"
                " tiers the console reads it in; export_run writes the playback of a run as CSV or"
                " JSON text, with the digest of its manifest; pipeline_events reads the call "
                "records a job left through the pipeline, oldest first; reproduce submits the job "
                "that runs a succeeded run again, and answers at once with that job, to follow with"
                " wait_for_job. A run, a job or a trace of anybody else's is not found. A listing"
                " holds at most limit entries: the newest where before is not sent, and the page"
                " after the entry before names where it is. An export holds the first limit_frames"
                " windows of the run and at most as much text as the tool answers with; one too"
                " large is refused and says so."
            ),
            input_schema=_schema(
                {
                    "action": _property(
                        "string",
                        "What is asked of the runs, jobs and experiments.",
                        enum=list(_RUN_ACTIONS),
                    ),
                    "run_id": _property(
                        "string",
                        "The run, as list_runs names it or as the target_ref_id of the job that"
                        " made it: for get_run, get_metrics, export_run, reproduce, the playback"
                        " actions, and pipeline_events narrowed to one run.",
                    ),
                    "job_id": _property(
                        "string",
                        "A job, for pipeline_events: the job_id a submission answered with.",
                    ),
                    "trace_id": _property(
                        "string",
                        "A trace, for pipeline_events: the trace_id the result of a job names.",
                    ),
                    "limit": _property(
                        "integer",
                        "How many entries a listing holds, how many windows one page of playback"
                        " holds, or how many call records are read.",
                        minimum=1,
                        maximum=MAX_LIMIT,
                        default=_DEFAULT_LIMIT,
                    ),
                    "before": _property(
                        "string",
                        "The last id of the page before, as the listing names it: a job_id, a"
                        " run_id or an experiment_id. Left out, the first page is answered.",
                    ),
                    "status": _member_property(
                        "Only the jobs in this state, for list_jobs. Left out, every state.",
                        JobStatus,
                    ),
                    "window_ms": _property(
                        "integer",
                        "The length of the windows a run is folded into for its playback, in"
                        " milliseconds. The length the run was made with where left out.",
                        minimum=1,
                        maximum=MAX_WINDOW_MS,
                    ),
                    "from_idx": _property(
                        "integer",
                        "The first window of the page of playback_frames, counted from zero.",
                        minimum=0,
                        default=0,
                    ),
                    "window_idx": _property(
                        "integer", "The window playback_detail reads, counted from zero.", minimum=0
                    ),
                    "node_id": _property("string", "The node playback_detail reads in its window."),
                    "format": _property(
                        "string",
                        "The format of an export.",
                        enum=list(_FORMATS),
                        default=_DEFAULT_FORMAT,
                    ),
                    "limit_frames": _property(
                        "integer",
                        "How many windows an export writes, the first ones of the run.",
                        minimum=1,
                        maximum=MAX_EXPORT_FRAMES,
                        default=_DEFAULT_EXPORT_FRAMES,
                    ),
                    "replay_mode": _member_property(
                        "How the reproduced run is made: from the decisions the parent run "
                        "recorded,"
                        " or by running its plan again.",
                        ReplayMode,
                        default=_DEFAULT_REPRODUCE.replay_mode,
                    ),
                    "submitted_host": _property(
                        "string",
                        "The name of the host that submits the job, as its record names it.",
                    ),
                    "idempotency_key": _property(
                        "string",
                        "A key of the caller's own that makes the submission idempotent: the same"
                        " key with the same request is answered with the job it first made, and"
                        " never starts another.",
                    ),
                },
                ("action",),
            ),
            handler=_manage_run,
        )
    )
    server.register_tool(
        ToolSpec(
            name="run_analysis",
            description=(
                "The analyses the gateway makes of runs and of a twin. coverage_delta: a coverage"
                " field against the baseline it was set from, at every point of their grid, in dB;"
                " the request names two coverage fields compute_coverage answered with, and the"
                " venues they were computed over must be ones the signed-in user may read."
                " correlation: why a metric of a run moved, against a baseline run where one is"
                " named. recommend_stations: which base stations of a twin session's scene to leave"
                " on, best first, an estimate and not the result of a run; the stations the venue's"
                " Live Site locks are never offered to be switched off, and naming one to switch "
                "off is refused with SITE_BOUNDARY_LOCKED. data_dictionary: the fields of every "
                "kind of data a run leaves, as the Run Data Center reads them. Its sources list "
                "the kinds, and fields holds one page of their fields, or of the fields of one "
                "source where source names one; field_count says how many the choice holds and "
                "offset where the page starts. A run, a session or a venue of anybody else's is "
                "not found."
            ),
            input_schema=_schema(
                {
                    "action": _property(
                        "string", "Which analysis is asked for.", enum=list(_ANALYSIS_ACTIONS)
                    ),
                    "request": _property(
                        "object",
                        "The request, as the gateway's own analysis takes it. For coverage_delta:"
                        " current_field_id and baseline_field_id, two coverage fields"
                        " compute_coverage answered with. For recommend_stations, as the platform's"
                        " StationRecommendationRequest: session_id of a twin session of the "
                        "signed-in user, and where wanted candidate_station_ids, the stations that "
                        "may be switched off; min_rsrp_dbm; target_coverage_ratio;"
                        " min_effective_throughput_mbps; and max_combinations, at most 1024 by"
                        " default.",
                    ),
                    "run_id": _property(
                        "string", "The run whose metric is explained, for correlation."
                    ),
                    "metric": _property(
                        "string",
                        "The metric of the run that moved, for correlation; delivery_ratio where"
                        " left out.",
                    ),
                    "node_id": _property(
                        "string", "The node of the run whose metric is explained, for correlation."
                    ),
                    "window_idx": _property(
                        "integer",
                        "The statistics window of the run the change is placed in, counted from"
                        " zero; the whole run where left out.",
                        minimum=0,
                    ),
                    "baseline_run_id": _property(
                        "string",
                        "The run the metric is compared with, for correlation; the run before the"
                        " change where none is named.",
                    ),
                    "source": _property(
                        "string",
                        "One kind of data of the dictionary, by the source_id that its sources list"
                        " names; every kind where left out.",
                    ),
                    "limit": _property(
                        "integer",
                        "How many fields one page of the dictionary holds.",
                        minimum=1,
                        maximum=MAX_LIMIT,
                        default=MAX_LIMIT,
                    ),
                    "offset": _property(
                        "integer",
                        "Where the page of the dictionary starts among the fields of the choice,"
                        " counted from zero.",
                        minimum=0,
                        default=0,
                    ),
                },
                ("action",),
            ),
            handler=_run_analysis,
        )
    )
    server.register_tool(
        ToolSpec(
            name="algorithm_lab",
            description=(
                "The algorithms the platform benchmarks against one another. list: every algorithm,"
                " with the schema of its parameters. run: one algorithm on one input. compare:"
                " several algorithms on one input with one set of parameters, each result beside "
                "the others; an algorithm that fails does not stop the others and its result says "
                "that it failed. An algorithm is run on what inputs names: the data of a finished "
                "run, of a Twin Venue or of an archived curve asset; or, where nothing is named, "
                "on its own modelled data. A run, a venue or an asset of anybody else's is not "
                "found. Every number of a result says whether it was measured on this host or "
                "modelled. Nothing is stored, and the same input with the same seed gives the same "
                "result."
            ),
            input_schema=_schema(
                {
                    "action": _property(
                        "string", "What is asked of the algorithms.", enum=list(_LAB_ACTIONS)
                    ),
                    "algorithm_id": _property(
                        "string",
                        "The algorithm to run, for run: an algorithm_id that list answers with.",
                    ),
                    "algorithm_ids": {
                        "type": "array",
                        "description": (
                            "The algorithms to compare, for compare, in the order they are read "
                            "side by side: algorithm_ids that list answers with."
                        ),
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "maxItems": MAX_LIMIT,
                    },
                    "inputs": _property(
                        "object",
                        "What the algorithms are run on, as the platform's AlgorithmBenchmarkInput:"
                        " run_id of a finished run; venue_id of a Twin Venue; dataset_uri and"
                        " dataset_sha256 of an archived curve asset, named as <asset_id>@<version> "
                        "or by its digest and never by a path, the digest given only beside the"
                        " name; and seed, a whole number from 0 to"
                        " 9223372036854775807 that the algorithm's random stream is drawn from."
                        " Left out, an algorithm runs on its own modelled data.",
                    ),
                    "params": _property(
                        "object",
                        "The parameters of the algorithms, each as the param_schema the list "
                        "answers with takes it, given to every algorithm compared. Left out, each "
                        "takes its"
                        " own defaults.",
                    ),
                },
                ("action",),
            ),
            handler=_algorithm_lab,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="gpu_compute_kernel",
            description=(
                "Run one compute kernel of the platform over the arrays sent, on the compute "
                "backend named, and answer with its arrays as lists of numbers. Nothing is stored, "
                "and the same arguments give the same answer. kernel names what is computed. "
                "link_budget: the budget of links given by their distance, frequency and power. "
                "monte_carlo: the SINR of trials of one link under shadowing, and what the trials "
                "say. coverage: what every point of a grid receives from a set of stations. "
                "doppler: the carrier Doppler shift of every transmitter and receiver. coupling: "
                "the Interference Coupling of sources and receivers, which computes four things "
                "and takes operation to name one: pairwise_geometry, band_overlap, in_band_power "
                "or prune_mask, which reads physics alone and never the Logical Links. ray_aabb: "
                "where segments meet boxes. orbit_visibility: where the satellites of orbits stand "
                "and which of them are in sight, which computes three things and takes operation "
                "to name one: walker_positions, visibility_matrix or inter_satellite_los. Each "
                "argument description says which kernel takes it. A kernel refuses what is not "
                "sound — a distance that is not positive, an array of another shape — before "
                "anything is computed, and its refusal names the argument. An answer holds at most"
                f" {MAX_ANSWER_VALUES} values over all its arrays, so that it is sent whole: a call"
                " that would make more is refused (400) with the most it may name. A number of an"
                " answer that is NaN or infinite is written null."
            ),
            input_schema=_schema(kernel_arguments, ("kernel",)),
            handler=_gpu_compute_kernel,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_scheduler",
            description=(
                "The job scheduler of the compute host, for an Administrator alone. status: how "
                "many jobs may run at once, whether the scheduler is paused, how many jobs are "
                "pending and how many are running, the GPU worker slots and how many hold a batch, "
                "and how many workers hold a job. control: set max_job_workers, or paused, which "
                "leaves new jobs pending where it is true and starts the waiting ones where it is "
                "false; every change is written to the audit records. diagnostic_step: queue the "
                "smallest job there is, one short run of two nodes, to see the pipeline whole; it "
                "answers with the job, whose call records the pipeline_events action of manage_run "
                "reads. Anyone but an Administrator is refused (403 FORBIDDEN) for a read as for a "
                "change, and a refused attempt to change something is written to the audit records."
            ),
            input_schema=_schema(
                {
                    "action": _property(
                        "string", "What is asked of the scheduler.", enum=list(_SCHEDULER_ACTIONS)
                    ),
                    "max_job_workers": _property(
                        "integer",
                        "For control: how many jobs may run at once.",
                        minimum=1,
                        maximum=MAX_JOB_WORKERS,
                    ),
                    "paused": _property(
                        "boolean",
                        "For control: true leaves new jobs pending; false starts the waiting jobs "
                        "in"
                        " the order they were submitted.",
                    ),
                },
                ("action",),
            ),
            handler=_manage_scheduler,
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_gpu_host",
            description=(
                "What the compute host is and holds. health: its architecture, the model of its GPU"
                " where it has one, and how many GPU worker slots it lends. host_status: how busy "
                "it is, as the counts the gateway keeps tell it — jobs pending and running, the "
                "most jobs that run at once, and the GPU slots in use. engine_backends: every "
                "Engine Backend the platform knows and whether this host can run it, with why it "
                "cannot. capabilities: the Engine Capability Manifest of the engine this host "
                "executes with, its primitives, the state it lets a policy read and the knobs it "
                "lets one write. list_presets: the Scenario Presets registered on the host. "
                "list_constellations: the constellations the platform ships, each as a run names "
                "it. Nothing here measures the accelerator device itself: there is no GPU "
                "utilisation or memory to report."
            ),
            input_schema=_schema(
                {
                    "action": _property(
                        "string", "What is asked of the compute host.", enum=list(_HOST_ACTIONS)
                    ),
                },
                ("action",),
            ),
            handler=_manage_gpu_host,
            annotations=dict(_READ_ONLY),
        )
    )
