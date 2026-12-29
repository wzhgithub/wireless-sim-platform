"""The MCP tools of simulation, coverage and the twin's analyses.

Eleven tools, each a thin adapter over what the gateway already does: ``GatewayService`` admits
the jobs, ``TwinAnalyses`` computes the coverage, the comparison, the recommendation and the
playback, and the realtime store keeps the streams. No physics, no authorization rule and no
response shape is written a second time here.

**Who sees what.** A tool answers only for what its caller may read. A job, a run, a session, a
stream, a scene or a venue that belongs to another user is not found (404), exactly as it is over
HTTP, whatever the caller already knows about it; an Administrator reads everything. The
gateway's own checks carry this, with two exceptions, which the gateway's HTTP routes guard
themselves and this module guards the same way: a job, which ``GatewayService.get_job`` answers
for whoever asks, and a coverage field the gateway keeps, which is fitted only to a walk of its
own venue.

**Arguments.** An argument that is missing, of the wrong type or outside its range is refused
with ``SCHEMA_VALIDATION_ERROR`` (400) before anything is looked up, and the refusal names the
argument. An argument sent as ``null`` counts as one that was not sent. A refusal the platform
itself raises — a typed error of the compiler, the engine or an analysis — is passed on as it is.

**Waiting.** ``wait_for_job`` is the one tool that waits, and the one place in this module that
reads the clock: its wait is wall-clock time in the gateway, never simulation time.

Nothing is kept between calls: the module holds its functions and read-only tables alone, every
input schema is made for the server that registers the tools, and a tool works only from the
context and the arguments of its own call.
"""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from pydantic import BaseModel, ValidationError

from wsim.contracts import (
    EngineBackendKind,
    ExperimentSpec,
    JobKind,
    JobResponse,
    JobStatus,
    ResourceNotFoundError,
    ScenarioSpec,
    SchemaValidationError,
)
from wsim.contracts.gateway_api import JobSubmitRequest, RealtimeStreamResponse
from wsim.contracts.twin import (
    BiasRegressionRequest,
    CoverageGridSpec,
    StationRecommendationRequest,
)
from wsim.gateway import identity
from wsim.gateway.constellation_view import built_in_constellation
from wsim.gateway.twin_analysis import CompareRunsRequest, version_key
from wsim.mcp import McpContext, McpServer, ToolSpec
from wsim.realtime import StoredRealtimeStream
from wsim.twin.replay import MAX_WINDOW_MS

if TYPE_CHECKING:  # the gateway is heavy; its type is needed for annotations alone
    from wsim.gateway.service import GatewayService

__all__ = ["register_sim_tools"]

#: How long ``wait_for_job`` waits when its caller says nothing, and the longest it may be asked to.
DEFAULT_WAIT_S = 10.0
MAX_WAIT_S = 60.0
#: How often ``wait_for_job`` reads the job by default, and the slowest and the fastest
#: it may be told to read it.
DEFAULT_POLL_INTERVAL_S = 0.1
MIN_POLL_INTERVAL_S = 0.02
MAX_POLL_INTERVAL_S = 2.0
#: How many windows one page of ``playback_query`` holds by default, and the most it may hold.
DEFAULT_PLAYBACK_PAGE = 10
MAX_PLAYBACK_PAGE = 20
#: The length of the statistics windows a job aggregates its run into when nothing is asked for.
DEFAULT_WINDOW_MS = 100

#: A job whose state will not change again.
_ENDED: frozenset[JobStatus] = frozenset(
    {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
)
_PLAYBACK_MODES: tuple[str, ...] = ("meta", "frames", "detail")

#: Where the Web Console opens each kind of target: the console's own route, and the name of the
#: query parameter its page reads the target from. These are the addresses the console links to.
_VIEWPORT: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "run": ("/twin/playback", "run_id"),
        "scene": ("/twin/workbench", "bundle_id"),
        "venue": ("/twin", "venue"),
        "constellation": ("/constellation-view", "constellation"),
    }
)

#: The views a link may ask the Web Console to open a target with, and the panel it may ask the
#: console to open beside it, by the names the console gives them.
_VIEWPORT_PRESETS: tuple[str, ...] = (
    "overview",
    "street",
    "riverside",
    "top-down",
    "follow",
    "corner",
)
_VIEWPORT_PANELS: tuple[str, ...] = ("open", "collapsed", "monitor", "edit", "analysis")
#: How a link says true and false: a query parameter is text, and the console reads these two.
_LINK_ON, _LINK_OFF = "1", "0"
#: How long the id of a node a link follows may be, in characters.
MAX_FOLLOWED_NODE_ID_CHARS = 128

#: MCP's own hint that a tool changes nothing, for the tools that only read: a client may then
#: call them without asking its user each time.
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


def _text(args: dict[str, Any], name: str) -> str:
    value = _required(args, name)
    if not isinstance(value, str):
        raise _wrong_type(name, value, "a string")
    return value


def _text_or_none(args: dict[str, Any], name: str) -> str | None:
    return None if _sent(args, name) is None else _text(args, name)


def _bounds(low: float | None, high: float | None, *, low_open: bool = False) -> str:
    """``"greater than 0 and at most 60"``, ``"at least 1"``, ``"at most 20"``."""
    lower = None if low is None else ("greater than" if low_open else "at least") + f" {low:g}"
    upper = None if high is None else f"at most {high:g}"
    return " and ".join(part for part in (lower, upper) if part is not None)


def _integer(
    args: dict[str, Any],
    name: str,
    *,
    default: int | None = None,
    at_least: int | None = None,
    at_most: int | None = None,
) -> int | None:
    """The integer argument ``name`` inside its bounds, where it has any; else ``default``."""
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong_type(name, value, "an integer")
    if (at_least is not None and value < at_least) or (at_most is not None and value > at_most):
        raise _refusal(
            name,
            f"must be {_bounds(at_least, at_most)}, not {value}",
            reason="out_of_range",
            minimum=at_least,
            maximum=at_most,
        )
    return value


def _number(
    args: dict[str, Any],
    name: str,
    *,
    default: float,
    low: float,
    high: float,
    low_open: bool = False,
) -> float:
    """The number argument ``name`` between ``low`` and ``high``; ``default`` when unsent.

    A value that is not finite is outside every pair of bounds, so it is refused with the rest.
    """
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise _wrong_type(name, value, "a number")
    number = float(value)
    inside = low < number <= high if low_open else low <= number <= high
    if not inside:
        raise _refusal(
            name,
            f"must be {_bounds(low, high, low_open=low_open)}, not {number:g}",
            reason="out_of_range",
            minimum=low,
            maximum=high,
        )
    return number


def _flag(args: dict[str, Any], name: str, *, default: bool) -> bool:
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _wrong_type(name, value, "a boolean")
    return value


def _not_one_of(name: str, value: Any, allowed: Sequence[str]) -> SchemaValidationError:
    listed = ", ".join(repr(item) for item in allowed)
    shown = repr(value) if isinstance(value, str) else _kind(value)
    return _refusal(
        name, f"must be one of {listed}, not {shown}", reason="not_one_of", allowed=list(allowed)
    )


def _one_of(args: dict[str, Any], name: str, allowed: Sequence[str]) -> str:
    """A required argument that must be one of ``allowed``."""
    value = _required(args, name)
    if not isinstance(value, str) or value not in allowed:
        raise _not_one_of(name, value, allowed)
    return value


def _names(args: dict[str, Any], name: str) -> tuple[str, ...]:
    """A required argument that is a list of non-empty strings, at least one of them."""
    value = _required(args, name)
    if not isinstance(value, list):
        raise _wrong_type(name, value, "an array of non-empty strings")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise _refusal(
                name, "must hold non-empty strings only", reason="wrong_type", expected="string"
            )
        names.append(item)
    if not names:
        raise _refusal(name, "must hold at least one string", reason="empty")
    return tuple(names)


def _object_of[Model: BaseModel](args: dict[str, Any], name: str, model: type[Model]) -> Model:
    """The object argument ``name``, read as the contract ``model``.

    What the contract refuses is refused as a schema error that names the argument and lists each
    field that is wrong and why, as the discovery and scene tools answer; what was sent is not
    echoed back.
    """
    value = _required(args, name)
    if not isinstance(value, dict):
        raise _wrong_type(name, value, "an object")
    try:
        return model.model_validate(value)
    except ValidationError as error:
        errors = [
            {
                "field": ".".join(str(part) for part in item["loc"]),
                "message": str(item["msg"]),
                "type": str(item["type"]),
            }
            for item in error.errors()
        ]
        wrong = "; ".join(f"{item['field']}: {item['message']}" for item in errors)
        raise _refusal(
            name, f"is not a valid {model.__name__}: {wrong}", reason="malformed", errors=errors
        ) from error


def _engine_backend(args: dict[str, Any]) -> EngineBackendKind:
    """The engine a job is asked for: the reference engine when the caller names none."""
    name = _text_or_none(args, "engine_backend")
    if name is None:
        return EngineBackendKind.PYTHON_REF
    offered = tuple(kind.value for kind in EngineBackendKind)
    try:
        return EngineBackendKind(name)
    except ValueError:
        raise _not_one_of("engine_backend", name, offered) from None


# ---------------------------------------------------------------------------
# What the tools are adapters of
# ---------------------------------------------------------------------------


def _service(ctx: McpContext) -> GatewayService:
    """The gateway of this call, typed: a context holds it without a type of its own."""
    service: GatewayService = ctx.service
    return service


def _visible_job(ctx: McpContext, job_id: str) -> JobResponse:
    """The job ``job_id`` as its caller may read it; anybody else's job is not found for them.

    ``GatewayService.get_job`` answers for every job of the host whoever asks, so the rule of the
    gateway's own route stands here: an Administrator reads any job, a user only their own, and a
    job that is somebody else's is not found (404) and never refused, so nothing says whose it is.
    """
    job = _service(ctx).get_job(job_id)
    if not identity.job_visible_to(ctx.actor, job.submitted_by_user_id):
        raise ResourceNotFoundError(
            f"job job_id={job_id!r} is not registered", details={"job_id": job_id}
        )
    return job


def _submission(
    ctx: McpContext,
    args: dict[str, Any],
    *,
    kind: JobKind,
    scenario: ScenarioSpec | None,
    experiment: ExperimentSpec | None,
) -> dict[str, Any]:
    """Admit a job for the caller and answer with it at once; the gateway does the work."""
    window_ms = _integer(args, "window_ms", at_least=1)
    request = JobSubmitRequest(
        job_kind=kind,
        scenario=scenario,
        experiment=experiment,
        engine_backend=_engine_backend(args),
        venue_ref=_text_or_none(args, "venue_ref"),
        window_ms=DEFAULT_WINDOW_MS if window_ms is None else window_ms,
        no_cache=_flag(args, "no_cache", default=False),
    )
    job = _service(ctx).submit_job(request, _text_or_none(args, "idempotency_key"), actor=ctx.actor)
    return job.model_dump(mode="json")


def _compute_coverage(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    grid = _object_of(args, "grid", CoverageGridSpec)
    field = _service(ctx).twin_analyses.coverage_field(
        ctx.actor,
        _text(args, "venue_id"),
        grid,
        session_id=_text_or_none(args, "session_id"),
        bundle_id=_text_or_none(args, "bundle_id"),
    )
    # The whole field, as its contract writes it. One too large for the context budget is cut to
    # its first rows by the server, which says so beside what it kept.
    return field.model_dump(mode="json")


def _submit_simulation(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    scenario = _object_of(args, "scenario", ScenarioSpec)
    return _submission(ctx, args, kind=JobKind.SINGLE_RUN, scenario=scenario, experiment=None)


def _submit_experiment(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    experiment = _object_of(args, "experiment", ExperimentSpec)
    return _submission(ctx, args, kind=JobKind.EXPERIMENT, scenario=None, experiment=experiment)


def _job_status(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    return _visible_job(ctx, _text(args, "job_id")).model_dump(mode="json")


def _wait_for_job(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """Wait for a job to end, within the time asked for; a job that has not ended is no failure."""
    job_id = _text(args, "job_id")
    timeout_s = _number(
        args, "timeout_s", default=DEFAULT_WAIT_S, low=0.0, high=MAX_WAIT_S, low_open=True
    )
    interval_s = _number(
        args,
        "poll_interval_s",
        default=DEFAULT_POLL_INTERVAL_S,
        low=MIN_POLL_INTERVAL_S,
        high=MAX_POLL_INTERVAL_S,
    )
    deadline = time.monotonic() + timeout_s
    while True:
        # The job is read as its caller may read it on every poll, as on the first.
        job = _visible_job(ctx, job_id)
        if job.status in _ENDED:
            return {"job": job.model_dump(mode="json"), "timed_out": False}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"job": job.model_dump(mode="json"), "timed_out": True}
        time.sleep(min(interval_s, remaining))


def _calibrate_field(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    service = _service(ctx)
    request = _object_of(args, "request", BiasRegressionRequest)
    # The gateway keeps the fields it computed, for every caller alike. A walk is fitted to a
    # field of its own venue only — the rule of the gateway's route — so that the walk of a venue
    # the caller may read is never set against a field of a venue they may not.
    kept = service.twin_analyses.coverage.field_of(request.field_id)
    if kept is not None and kept.venue_id != request.venue_id:
        raise ResourceNotFoundError(
            f"coverage field field_id={request.field_id!r} is not in venue {request.venue_id!r}",
            details={"field_id": request.field_id, "venue_id": request.venue_id},
        )
    return service.twin_analyses.fit_measured_bias(ctx.actor, request).model_dump(mode="json")


def _compare_runs(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    request = CompareRunsRequest(
        run_ids=_names(args, "run_ids"), baseline_run_id=_text_or_none(args, "baseline_run_id")
    )
    compared = _service(ctx).twin_analyses.compare_runs(ctx.actor, request)
    return compared.model_dump(mode="json")


def _recommend_stations(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    request = _object_of(args, "request", StationRecommendationRequest)
    recommended = _service(ctx).twin_analyses.recommend_stations(ctx.actor, request)
    return recommended.model_dump(mode="json")


def _playback_query(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    analyses = _service(ctx).twin_analyses
    run_id = _text(args, "run_id")
    mode = _one_of(args, "mode", _PLAYBACK_MODES) if _sent(args, "mode") is not None else "meta"
    from_idx = _integer(args, "from_idx", at_least=0)
    limit = _integer(args, "limit", at_least=1, at_most=MAX_PLAYBACK_PAGE)
    window_ms = _integer(args, "window_ms", at_least=1, at_most=MAX_WINDOW_MS)
    if mode == "detail":
        window_idx = _integer(args, "window_idx", at_least=0)
        node_id = _text_or_none(args, "node_id")
        if window_idx is None or not node_id:
            missing = [
                name
                for name, value in (("window_idx", window_idx), ("node_id", node_id))
                if value is None or value == ""
            ]
            raise SchemaValidationError(
                'a "detail" playback needs ' + " and ".join(missing),
                details={"reason": "missing_argument", "missing": missing},
            )
        detail = analyses.playback_detail(
            ctx.actor, run_id, window_idx=window_idx, node_id=node_id, window_ms=window_ms
        )
        return detail.model_dump(mode="json")
    if mode == "frames":
        page = analyses.playback_frames(
            ctx.actor,
            run_id,
            from_idx=0 if from_idx is None else from_idx,
            limit=DEFAULT_PLAYBACK_PAGE if limit is None else limit,
            window_ms=window_ms,
        )
        return page.model_dump(mode="json")
    return analyses.playback_meta(ctx.actor, run_id, window_ms=window_ms).model_dump(mode="json")


def _stream_summary(stored: StoredRealtimeStream) -> dict[str, Any]:
    """A stored stream as the gateway's API shows it: its configuration and when it was written."""
    return RealtimeStreamResponse(
        config=stored.config, created_at=stored.created_at, updated_at=stored.updated_at
    ).model_dump(mode="json")


def _realtime_status(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    service = _service(ctx)
    stream_id = _text_or_none(args, "stream_id")
    if stream_id is None:
        # Each stream is listed as its viewer may read it, with what the ingest service counts
        # for it: the counts are the status of the stream.
        streams = [
            {
                **_stream_summary(stored),
                "counters": service.realtime.counters(stored.config.stream_id).model_dump(
                    mode="json"
                ),
            }
            for stored in service.realtime_store.list_streams(viewer=ctx.actor)
        ]
        return {"count": len(streams), "streams": streams}
    # Reading the stream as its viewer is the check: one they may not read is not found (404).
    stored = service.realtime_store.get_stream(stream_id, viewer=ctx.actor)
    return {
        "stream": _stream_summary(stored),
        "snapshot": service.realtime.snapshot(stream_id).model_dump(mode="json"),
    }


def _link_option(args: dict[str, Any], name: str, allowed: Sequence[str]) -> str | None:
    """One of ``allowed`` where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, str) or value not in allowed:
        raise _not_one_of(name, value, allowed)
    return value


def _link_switch(args: dict[str, Any], name: str) -> str | None:
    """How the link carries the boolean argument ``name``: ``"1"``, ``"0"``, or ``None`` where it
    was not sent. A value that is not a boolean is refused, whatever it spells."""
    if _sent(args, name) is None:
        return None
    return _LINK_ON if _flag(args, name, default=False) else _LINK_OFF


def _followed_node_id(args: dict[str, Any]) -> str | None:
    """The id of the node a link asks the console to follow, where it names one.

    It is text that says something, of at most :data:`MAX_FOLLOWED_NODE_ID_CHARS` characters,
    that can be written as UTF-8 and holds no control character. A link carries it inside a query
    string, where a line break would end the link and anything that reads it would read the rest
    as another line.
    """
    name = "follow_node_id"
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _wrong_type(name, value, "a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(name, "must be UTF-8 text", reason="not_utf8") from None
    if not value.strip():
        raise _refusal(name, "must be a non-empty string", reason="empty")
    if len(value) > MAX_FOLLOWED_NODE_ID_CHARS:
        raise _refusal(
            name,
            f"must be at most {MAX_FOLLOWED_NODE_ID_CHARS} characters long, not {len(value)}",
            reason="out_of_range",
            maximum=MAX_FOLLOWED_NODE_ID_CHARS,
        )
    controls = sorted(
        {f"U+{ord(char):04X}" for char in value if unicodedata.category(char) == "Cc"}
    )
    if controls:
        raise _refusal(
            name,
            "must hold no control character; it holds " + ", ".join(controls),
            reason="control_character",
            characters=controls,
        )
    return value


def _open_in_viewport(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    service = _service(ctx)
    kind = _one_of(args, "kind", tuple(_VIEWPORT))
    target_id = _text(args, "target_id")
    window_idx = _integer(args, "window_idx", at_least=0)
    version = _text_or_none(args, "version")
    # How the console is to open the target is read before the target is looked up, as every
    # argument is: what the link is to carry is settled first, and no link is made until it is.
    # An option left out, or sent as null, is not carried at all.
    options = {
        name: carried
        for name, carried in (
            ("preset", _link_option(args, "preset", _VIEWPORT_PRESETS)),
            ("follow_node_id", _followed_node_id(args)),
            ("autoplay", _link_switch(args, "autoplay")),
            ("loop", _link_switch(args, "loop")),
            ("panel", _link_option(args, "panel", _VIEWPORT_PANELS)),
            ("pip", _link_switch(args, "pip")),
        )
        if carried is not None
    }
    # The target is read as its caller may read it before any link is made to it: a run, a scene
    # or a venue they may not read is not found (404), as is a constellation the platform does not
    # ship.
    if kind == "run":
        service.twin_analyses.visible_run(ctx.actor, target_id)
    elif kind == "scene":
        service.twin.get_scene(ctx.actor, target_id)
    elif kind == "venue":
        if version is None:  # the venue's newest version is opened when none is named
            versions = service.twin.list_venues(ctx.actor, venue_id=target_id)
            if not versions:
                raise ResourceNotFoundError(
                    f"venue venue_id={target_id!r} is not registered",
                    details={"venue_id": target_id},
                )
            version = max(versions, key=lambda summary: version_key(summary.version)).version
        service.twin.get_venue(ctx.actor, target_id, version)
    else:
        built_in_constellation(target_id)
    params: dict[str, Any] = {_VIEWPORT[kind][1]: target_id}
    if kind == "run" and window_idx is not None:
        params["window_idx"] = window_idx
    if kind == "venue":
        params["version"] = version
    # The options follow the target in the link, each written as one value of the query string.
    params.update(options)
    return {
        "kind": kind,
        "target_id": target_id,
        "url_path": f"{_VIEWPORT[kind][0]}?{urlencode(params)}",
        "params": params,
    }


# ---------------------------------------------------------------------------
# The tools as a client sees them
# ---------------------------------------------------------------------------


def _input_schema(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    """The input schema of a tool: an object of ``properties``, of which ``required`` must be sent.

    A property that is the JSON Schema of a contract may bring definitions under ``$defs``; JSON
    Schema resolves them from the root of the schema, so they are moved there.
    """
    lifted = {
        name: {key: value for key, value in schema.items() if key != "$defs"}
        for name, schema in properties.items()
    }
    definitions = {
        key: definition
        for schema in properties.values()
        for key, definition in schema.get("$defs", {}).items()
    }
    schema: dict[str, Any] = {"type": "object", "properties": lifted}
    if required:
        schema["required"] = list(required)
    if definitions:
        schema["$defs"] = definitions
    return schema


def _property(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, **rules}


def register_sim_tools(server: McpServer) -> None:
    """Register the eleven tools of simulation, coverage and the twin's analyses on ``server``.

    Each is registered under its own name. The server keeps a copy of every input schema, and the
    schemas are made here for the server being registered, so two servers share nothing.
    """
    job_id = _property(
        "string", "The id of a job, as submit_simulation or submit_experiment answered with it."
    )
    run_id = _property("string", "The id of a run: the target_ref_id of the job that made it.")
    # What a submission may name beside what it runs, and what both submission tools share.
    submission = {
        "idempotency_key": _property(
            "string",
            "A key of the caller's own that makes the submission idempotent: the same key sent"
            " with the same request is answered with the job it first made, and never starts"
            " another.",
        ),
        "engine_backend": _property(
            "string",
            "The Simulation Engine to run the job on.",
            enum=[kind.value for kind in EngineBackendKind],
            default=EngineBackendKind.PYTHON_REF.value,
        ),
        "venue_ref": _property(
            "string",
            "The Twin Venue the run is made in, as venue_id@version; it is written on the run's"
            " manifest.",
        ),
        "window_ms": _property(
            "integer",
            "The length of the statistics windows the run is aggregated into, in milliseconds.",
            minimum=1,
            default=DEFAULT_WINDOW_MS,
        ),
        "no_cache": _property(
            "boolean",
            "Compile the scenario again even where a plan compiled from it is kept.",
            default=False,
        ),
    }

    server.register_tool(
        ToolSpec(
            name="compute_coverage",
            description=(
                "Compute a coverage field over a Twin Venue: the reference-signal power at every"
                " point of a rectangular grid, from the stations of one of the venue's scenes. An"
                " estimate by a link budget and not the result of a run: source says what traced it"
                " and confidence_level how far to trust it. The scene is the one of session_id,"
                " else of bundle_id, else the venue's scene that names its newest version. The"
                " answer is the whole field: values holds one row for each step in y from min_y"
                " and, in a row, one value for each step in x from min_x, in unit. A field too"
                " large for the context budget is cut to its first rows and marked truncated;"
                " ask then for a larger step_m or smaller bounds_m."
            ),
            input_schema=_input_schema(
                {
                    "venue_id": _property("string", "The Twin Venue the grid lies over."),
                    "grid": {
                        key: value
                        for key, value in CoverageGridSpec.model_json_schema().items()
                        if key != "$defs"
                    },
                    "session_id": _property(
                        "string", "A twin session whose scene's stations compute the field."
                    ),
                    "bundle_id": _property(
                        "string", "A scene of the library whose stations compute the field."
                    ),
                },
                ("venue_id", "grid"),
            ),
            handler=_compute_coverage,
        )
    )
    server.register_tool(
        ToolSpec(
            name="submit_simulation",
            description=(
                "Submit one scenario to run on the Simulation Engine and answer at once with its"
                " job; the run itself happens in the background. Follow the job with wait_for_job,"
                " or with job_status. Once it has succeeded, target_ref_id is the run, to read"
                " with playback_query and compare_runs and to open with open_in_viewport. A"
                " scenario the host cannot run is refused before any job is recorded."
            ),
            input_schema=_input_schema(
                {
                    "scenario": _property(
                        "object", "The scenario to run: a ScenarioSpec of the platform."
                    ),
                    **submission,
                },
                ("scenario",),
            ),
            handler=_submit_simulation,
        )
    )
    server.register_tool(
        ToolSpec(
            name="submit_experiment",
            description=(
                "Submit an experiment, whose scenario runs once for each seed and for each"
                " combination of its sweep, and answer at once with its job: the runs happen in"
                " the background. Follow the job with wait_for_job or job_status. Once it has"
                " succeeded, target_ref_id is the experiment's id and result.run_count how many"
                " runs it made. An experiment the host cannot run is refused before any job is"
                " recorded."
            ),
            input_schema=_input_schema(
                {
                    "experiment": _property(
                        "object", "The experiment to run: an ExperimentSpec of the platform."
                    ),
                    **submission,
                },
                ("experiment",),
            ),
            handler=_submit_experiment,
        )
    )
    server.register_tool(
        ToolSpec(
            name="job_status",
            description=(
                "The state of a job the signed-in user submitted, or of any job for an"
                " Administrator: its status, the run or experiment it made, its error code and its"
                " result. A job of anybody else's is not found."
            ),
            input_schema=_input_schema({"job_id": job_id}, ("job_id",)),
            handler=_job_status,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="wait_for_job",
            description=(
                "Wait for a job to end — succeeded, failed or cancelled — reading it every"
                " poll_interval_s seconds, and answer with the job as it last stood. A job that has"
                " already ended is answered at once. A timeout is never a failure: when timeout_s"
                " has passed and the job has not ended, the answer says so with timed_out true and"
                " the job as it stands, and the same call can be made again."
            ),
            input_schema=_input_schema(
                {
                    "job_id": job_id,
                    "timeout_s": _property(
                        "number",
                        "How long to wait at the most, in seconds: greater than 0 and at most 60.",
                        exclusiveMinimum=0,
                        maximum=MAX_WAIT_S,
                        default=DEFAULT_WAIT_S,
                    ),
                    "poll_interval_s": _property(
                        "number",
                        "How long to leave between two readings of the job, in seconds.",
                        minimum=MIN_POLL_INTERVAL_S,
                        maximum=MAX_POLL_INTERVAL_S,
                        default=DEFAULT_POLL_INTERVAL_S,
                    ),
                },
                ("job_id",),
            ),
            handler=_wait_for_job,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="calibrate_field",
            description=(
                "Fit a coverage field to one measured walk a Twin Venue ships, and correct the"
                " field by the fit. The request names the venue, the field and the walk:"
                " field_id is a coverage field of that venue, either one compute_coverage answered"
                " with or one the venue ships, and asset_id the walk. The answer is the fitted"
                " line with its errors before and after the correction."
            ),
            input_schema=_input_schema(
                {"request": BiasRegressionRequest.model_json_schema()}, ("request",)
            ),
            handler=_calibrate_field,
        )
    )
    server.register_tool(
        ToolSpec(
            name="compare_runs",
            description=(
                "Put runs side by side, each against a baseline: the metrics of every run, and for"
                " each run that is not the baseline how far each of its metrics moved from the"
                " baseline's. A run of anybody else's is not found."
            ),
            input_schema=_input_schema(
                {
                    "run_ids": _property(
                        "array",
                        "The ids of the runs to put side by side.",
                        items={"type": "string", "minLength": 1},
                        minItems=1,
                    ),
                    "baseline_run_id": _property(
                        "string",
                        "The run the others are measured against. It need not be among run_ids; it"
                        " is compared with them then as well.",
                    ),
                },
                ("run_ids",),
            ),
            handler=_compare_runs,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="recommend_stations",
            description=(
                "Which base stations of a twin session's scene to leave on, best first, so that the"
                " scene is covered. An estimate by a link budget and not the result of a run. The"
                " stations the venue's Live Site locks are never offered to be switched off, and"
                " naming one to switch off is refused with SITE_BOUNDARY_LOCKED. The request names"
                " a session of the signed-in user; a session of anybody else's is not found."
            ),
            input_schema=_input_schema(
                {"request": StationRecommendationRequest.model_json_schema()}, ("request",)
            ),
            handler=_recommend_stations,
        )
    )
    server.register_tool(
        ToolSpec(
            name="playback_query",
            description=(
                "Read a finished run for its playback, in one of three tiers. meta, the default:"
                " the run's shape and its nodes. frames: one page of at most limit windows from"
                " window from_idx, with next_from_idx for the page that follows. detail: one node"
                " in one window with its packets, which needs window_idx and node_id. window_ms"
                " folds the run into windows of another length than the run was made with. A run"
                " of anybody else's is not found."
            ),
            input_schema=_input_schema(
                {
                    "run_id": run_id,
                    "mode": _property(
                        "string",
                        "Which tier of the playback to read.",
                        enum=list(_PLAYBACK_MODES),
                        default="meta",
                    ),
                    "from_idx": _property(
                        "integer",
                        "The first window of a page of frames, counted from zero.",
                        minimum=0,
                        default=0,
                    ),
                    "limit": _property(
                        "integer",
                        "How many windows one page of frames holds at the most.",
                        minimum=1,
                        maximum=MAX_PLAYBACK_PAGE,
                        default=DEFAULT_PLAYBACK_PAGE,
                    ),
                    "window_idx": _property(
                        "integer", "The window of the detail, counted from zero.", minimum=0
                    ),
                    "node_id": _property("string", "The node of the detail."),
                    "window_ms": _property(
                        "integer",
                        "The length of the windows, in milliseconds.",
                        minimum=1,
                        maximum=MAX_WINDOW_MS,
                    ),
                },
                ("run_id",),
            ),
            handler=_playback_query,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="realtime_status",
            description=(
                "The realtime streams through which a Live Site reports to the platform, as they"
                " stand. Without stream_id: every stream the signed-in user may read, each with how"
                " many events it took in by status. With stream_id: that stream and its snapshot:"
                " its counts, its entities and when its last event arrived. A stream of anybody"
                " else's is not found."
            ),
            input_schema=_input_schema(
                {
                    "stream_id": _property(
                        "string", "The stream to read; leave it out to list them."
                    )
                },
                (),
            ),
            handler=_realtime_status,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="open_in_viewport",
            description=(
                "The link that opens a run, a scene, a venue or a constellation the platform"
                " ships in the Web Console. The target is looked up for the signed-in user first,"
                " so a link is never made to what they may not read. url_path is relative to the"
                " origin the console is served from: open it at that origin followed by"
                " url_path. params are the parameters the link carries. For a venue, version names"
                " the version to open, and the venue's newest is opened when none is named; for a"
                " run, window_idx names a window of its playback. preset, follow_node_id, autoplay,"
                " loop, panel and pip say how the console is to open the target: the view to open"
                " it with, the node to follow, whether to play at once and to start again at the"
                " end, the panel to open beside it, and whether to open the small"
                " picture-in-picture view. Each is carried in the link only where it is sent, as"
                " one value of its query string: a boolean as 1 or 0."
            ),
            input_schema=_input_schema(
                {
                    "kind": _property("string", "What the link opens.", enum=list(_VIEWPORT)),
                    "target_id": _property(
                        "string",
                        "The id of the target: a run id, a scene's bundle_id, a venue_id or the ref"
                        " of a constellation the platform ships.",
                    ),
                    "version": _property("string", "The version of the venue to open."),
                    "window_idx": _property(
                        "integer", "A window of the run's playback, counted from zero.", minimum=0
                    ),
                    "preset": _property(
                        "string",
                        "The view to open the target with, by the name the Web Console gives it.",
                        enum=list(_VIEWPORT_PRESETS),
                    ),
                    "follow_node_id": _property(
                        "string",
                        "The id of the node the console's view follows. At most"
                        f" {MAX_FOLLOWED_NODE_ID_CHARS} characters, and no control character.",
                        minLength=1,
                        maxLength=MAX_FOLLOWED_NODE_ID_CHARS,
                    ),
                    "autoplay": _property(
                        "boolean",
                        "Whether the console plays the target at once, where it has a playback."
                        " The link carries it as autoplay=1 or autoplay=0.",
                    ),
                    "loop": _property(
                        "boolean",
                        "Whether the console starts the playback again at its end. The link"
                        " carries it as loop=1 or loop=0.",
                    ),
                    "panel": _property(
                        "string",
                        "The panel the console opens beside the target, by the name the Web"
                        " Console gives it.",
                        enum=list(_VIEWPORT_PANELS),
                    ),
                    "pip": _property(
                        "boolean",
                        "Whether the console opens its small picture-in-picture view. The link"
                        " carries it as pip=1 or pip=0.",
                    ),
                },
                ("kind", "target_id"),
            ),
            handler=_open_in_viewport,
            annotations=dict(_READ_ONLY),
        )
    )
