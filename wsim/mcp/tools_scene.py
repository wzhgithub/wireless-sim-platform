"""The discovery and scene tools of the MCP server: what an agent asks before it runs anything.

The eleven tools here are thin adapters over what the gateway already does. They list what
:class:`~wsim.gateway.GatewayService` lists and answer what its twin gateway answers, and decide
nothing of their own: who the caller is comes from the context, and what another ``User`` owns
or what belongs to a ``Live Site`` is refused by the gateway, exactly as it is over HTTP. Such a
refusal — a 404 that reveals nothing, a 403 that changes nothing — travels to the caller as it
was raised.

What the tools add is the reading of their arguments. An argument that is missing, of the wrong
shape or outside the names it accepts is refused with a ``SCHEMA_VALIDATION_ERROR`` (400) that
names the argument at fault, and so is an object that is not the contract it is read as: the
caller is told which field is wrong, and never sees an internal error for its own mistake. An
argument that is ``null`` counts as one left out, so a client that sends every property of a
schema is heard.

Every answer is a plain JSON object. The module holds nothing from one call to the next, and
each registration builds the schemas it registers, so no two servers share one.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum
from typing import Any, cast

from pydantic import BaseModel, ValidationError

from wsim.compute import resolve_backend
from wsim.contracts import (
    EngineBackendKind,
    PluginKind,
    PrimitiveCategory,
    ScenarioSpec,
    SchemaValidationError,
    TwinLiveEditRequest,
    TwinSceneBundle,
    TwinVenue,
    ValidateRequest,
    VenueKind,
)
from wsim.gateway.constellation_view import built_in_constellation, list_constellations
from wsim.mcp import McpContext, McpServer, ToolSpec
from wsim.scheduler import RunExecutor

__all__ = ["register_scene_tools"]

#: What ``edit_scene`` does with a session, and the first of them when ``mode`` is left out.
_EDIT_MODES = ("estimate", "recompute", "status")


# ---------------------------------------------------------------------------
# Reading arguments
# ---------------------------------------------------------------------------


def _missing(name: str) -> SchemaValidationError:
    """The refusal of a call that leaves out an argument it cannot do without."""
    return SchemaValidationError(f"{name} is required", details={"argument": name})


def _not_shaped(name: str, expected: str, value: Any) -> SchemaValidationError:
    """The refusal of an argument that is not of the shape the tool reads.

    The refusal names the argument and the shape it should have, never the value: that may be
    large, it cannot be sent as JSON in every case, and the caller already holds it.
    """
    return SchemaValidationError(
        f"{name} must be {expected}, not {type(value).__name__}",
        details={"argument": name, "expected": expected},
    )


def _text(arguments: dict[str, Any], name: str) -> str | None:
    """A text argument: ``None`` when it is left out or is ``null``."""
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _not_shaped(name, "a non-empty string", value)
    if not value:
        raise SchemaValidationError(
            f"{name} must be a non-empty string", details={"argument": name}
        )
    return value


def _required_text(arguments: dict[str, Any], name: str) -> str:
    """A text argument the call cannot do without."""
    value = _text(arguments, name)
    if value is None:
        raise _missing(name)
    return value


def _flag(arguments: dict[str, Any], name: str, *, default: bool) -> bool:
    """A boolean argument, ``default`` when it is left out or is ``null``."""
    value = arguments.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _not_shaped(name, "a boolean", value)
    return value


def _object(arguments: dict[str, Any], name: str) -> dict[str, Any] | None:
    """An object argument: ``None`` when it is left out or is ``null``."""
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _not_shaped(name, "an object", value)
    return value


def _required_object(arguments: dict[str, Any], name: str) -> dict[str, Any]:
    """An object argument the call cannot do without."""
    value = _object(arguments, name)
    if value is None:
        raise _missing(name)
    return value


def _one_of(arguments: dict[str, Any], name: str, allowed: Iterable[str], *, default: str) -> str:
    """An argument that must be one of ``allowed``, ``default`` when it is left out or ``null``."""
    names = list(allowed)
    value = arguments.get(name)
    if value is None:
        return default
    if not isinstance(value, str) or value not in names:
        raise SchemaValidationError(
            f"{name} must be one of: {', '.join(names)}",
            details={"argument": name, "allowed": names},
        )
    return value


def _member[E: Enum](arguments: dict[str, Any], name: str, members: type[E]) -> E | None:
    """The member of ``members`` an argument names, or ``None`` when it names none.

    What comes back is the enumeration's own member, which is what the gateway reads: the name
    itself is refused here when the enumeration does not have it, naming the ones it does.
    """
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _not_shaped(name, "the name of one of the allowed values", value)
    try:
        return members(value)
    except ValueError:
        allowed = [member.value for member in cast("Iterable[Enum]", members)]
        raise SchemaValidationError(
            f"{name} must be one of: {', '.join(allowed)}; {value!r} is not",
            details={"argument": name, "allowed": allowed},
        ) from None


def _positive_integer(arguments: dict[str, Any], name: str) -> int | None:
    """An integer argument of at least 1: ``None`` when it is left out or is ``null``."""
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise SchemaValidationError(
            f"{name} must be a positive integer", details={"argument": name}
        )
    return value


def _read_as[D: BaseModel](model: type[D], document: dict[str, Any], name: str) -> D:
    """``document`` read as ``model``, or the refusal that says which of its fields is wrong.

    The refusal carries one entry per field that failed — where it sits in ``document``, what is
    wrong with it and of what kind the fault is — under ``details.errors``, so a caller is told
    what to correct. The value that failed is not sent back: the caller holds it already.
    """
    try:
        return model.model_validate(document)
    except ValidationError as failure:
        errors = [
            {
                "field": ".".join(str(part) for part in item["loc"]) or name,
                "message": item["msg"],
                "type": item["type"],
            }
            for item in failure.errors(include_url=False)
        ]
        raise SchemaValidationError(
            f"{name} is not a valid {model.__name__}: {len(errors)} of its fields failed, the"
            f" first {errors[0]['field']}: {errors[0]['message']}",
            details={"errors": errors},
        ) from None


# ---------------------------------------------------------------------------
# Input schemas
# ---------------------------------------------------------------------------


def _schema(
    description: str, properties: dict[str, Any], required: Iterable[str] = ()
) -> dict[str, Any]:
    """The input schema of a tool: an object of described properties, and the required ones."""
    return {
        "type": "object",
        "description": description,
        "properties": properties,
        "required": list(required),
    }


def _text_property(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _flag_property(description: str, *, default: bool) -> dict[str, Any]:
    return {"type": "boolean", "description": description, "default": default}


def _object_property(description: str) -> dict[str, Any]:
    return {"type": "object", "description": description}


def _names_property(description: str, members: type[Enum]) -> dict[str, Any]:
    """A property that must be the name of one of ``members``."""
    return {
        "type": "string",
        "description": description,
        "enum": [member.value for member in cast("Iterable[Enum]", members)],
    }


# ---------------------------------------------------------------------------
# What each tool does
# ---------------------------------------------------------------------------


def _document(model: BaseModel) -> dict[str, Any]:
    """A gateway model as the plain JSON object a tool answers with."""
    document: dict[str, Any] = model.model_dump(mode="json")
    return document


def _host_capabilities(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    service = ctx.service
    capability = service.capabilities()
    compute = resolve_backend()
    return {
        "host_status": service.host_status().model_dump(mode="json"),
        "engine_backends": [
            backend.model_dump(mode="json") for backend in service.engine_backends()
        ],
        "tracers": list(service.tracers),
        "default_coverage_method": service.default_coverage_method,
        "cuda_version": service.cuda_version,
        "compute_backend": {
            "name": compute.backend_kind,
            "is_cuda": compute.backend_kind == "cuda",
            "device": compute.device,
            "fallback_reason": compute.fallback_reason,
        },
        "presets": [preset.model_dump(mode="json") for preset in service.list_presets()],
        "engine_capability_api": capability.engine_capability_api,
        "ns3_baseline_id": capability.ns3_baseline_id,
        "cpu_arch": capability.cpu_arch.value,
    }


def _list_primitives(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    category = _member(arguments, "category", PrimitiveCategory)
    with_schemas = _flag(arguments, "include_schemas", default=False)
    listed: list[dict[str, Any]] = []
    for primitive in ctx.service.capabilities().primitives:
        if category is not None and primitive.category != category:
            continue
        properties = primitive.params_json_schema.get("properties")
        entry: dict[str, Any] = {
            "primitive_id": primitive.primitive_id,
            "category": primitive.category.value,
            "version": primitive.version,
            "properties": sorted(properties) if isinstance(properties, dict) else [],
        }
        if with_schemas:
            entry["params_json_schema"] = primitive.params_json_schema
        listed.append(entry)
    return {"count": len(listed), "primitives": listed}


def _list_venues(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    venues = ctx.service.twin.list_venues(
        ctx.actor,
        venue_id=_text(arguments, "venue_id"),
        kind=_member(arguments, "kind", VenueKind),
    )
    return {"venues": [venue.model_dump(mode="json") for venue in venues]}


def _list_constellations(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    ref = _text(arguments, "ref")
    if ref is None:
        summaries = list_constellations()
        return {"constellations": [summary.model_dump(mode="json") for summary in summaries]}
    # The constellation's own document has no field for the name it is listed by.
    return {"ref": ref, **built_in_constellation(ref).model_dump(mode="json")}


def _list_plugins(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    kind = _member(arguments, "kind", PluginKind)
    manifests = sorted(
        RunExecutor().plugins.manifests.values(),
        key=lambda manifest: (manifest.plugin_id, manifest.version),
    )
    return {
        "plugins": [
            manifest.model_dump(mode="json")
            for manifest in manifests
            if kind is None or manifest.kind == kind
        ],
        "algorithms": [
            algorithm.model_dump(mode="json")
            for algorithm in ctx.service.twin_analyses.algorithms_list()
        ],
    }


def _list_scenes(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    bundles = ctx.service.twin.list_scenes(
        ctx.actor,
        venue_id=_text(arguments, "venue_id"),
        venue_version=_text(arguments, "venue_version"),
    )
    return {"bundles": [bundle.model_dump(mode="json") for bundle in bundles]}


def _inspect_scene(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    bundle_id = _text(arguments, "bundle_id")
    venue_id = _text(arguments, "venue_id")
    version = _text(arguments, "version")
    if (venue_id is None) != (version is None):
        # A version alone, or a venue without one, says which of the pair is missing.
        absent, partner = ("version", "venue_id") if version is None else ("venue_id", "version")
        raise SchemaValidationError(
            f"{absent} is required together with {partner}", details={"argument": absent}
        )
    if bundle_id is None and venue_id is None:
        raise SchemaValidationError(
            "nothing is named to read: give bundle_id, or venue_id with version",
            details={"argument": "bundle_id", "also_accepted": ["venue_id", "version"]},
        )
    twin = ctx.service.twin
    answer: dict[str, Any] = {}
    if bundle_id is not None:
        answer["scene"] = twin.get_scene(ctx.actor, bundle_id).model_dump(mode="json")
    if venue_id is not None and version is not None:
        answer["venue"] = twin.get_venue(ctx.actor, venue_id, version).model_dump(mode="json")
    return answer


def _save_venue(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    venue = _read_as(TwinVenue, _required_object(arguments, "venue"), "venue")
    return _document(ctx.service.twin.save_venue(ctx.actor, venue))


def _save_scene(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    bundle = _read_as(TwinSceneBundle, _required_object(arguments, "bundle"), "bundle")
    return _document(ctx.service.twin.save_scene(ctx.actor, bundle))


def _validate_scene(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    scenario = _read_as(ScenarioSpec, _required_object(arguments, "scenario"), "scenario")
    backend = (
        _member(arguments, "engine_backend", EngineBackendKind) or EngineBackendKind.PYTHON_REF
    )
    request = ValidateRequest(
        scenario=scenario, no_cache=_flag(arguments, "no_cache", default=False)
    )
    answer = ctx.service.validate(request, actor=ctx.actor, engine_backend=backend)
    return _document(answer)


def _edit_scene(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
    session_id = _required_text(arguments, "session_id")
    mode = _one_of(arguments, "mode", _EDIT_MODES, default=_EDIT_MODES[0])
    twin = ctx.service.twin
    if mode == "status":
        edit_seq = _positive_integer(arguments, "edit_seq")
        return _document(twin.recompute_status(ctx.actor, session_id, edit_seq=edit_seq))
    edit = _read_as(TwinLiveEditRequest, _required_object(arguments, "edit"), "edit")
    if edit.session_id != session_id:
        # As over HTTP: an edit whose body names another session contradicts its own address.
        raise SchemaValidationError(
            f"the edit names twin session {edit.session_id!r}, but was sent for session"
            f" {session_id!r}",
            details={"reason": "session_mismatch", "session_id": session_id},
        )
    if mode == "recompute":
        return _document(twin.recompute(ctx.actor, session_id, edit))
    return _document(twin.estimate(ctx.actor, session_id, edit))


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def register_scene_tools(server: McpServer) -> None:
    """Register the eleven discovery and scene tools on ``server``.

    Every call builds the tools and their schemas anew, so two servers share nothing, and the
    order the tools are listed in is the server's own: by name.
    """
    tools: tuple[ToolSpec, ...] = (
        ToolSpec(
            name="host_capabilities",
            description=(
                "What this compute host offers, to plan with before anything is run: how busy it"
                " is, which Engine Backends can run here and which tracers compute a Coverage"
                " Field, which compute backend the tensor kernels run on, the Scenario Presets"
                " registered, and the version identifiers of the Engine Capability Manifest."
                " Takes no arguments."
            ),
            input_schema=_schema("No arguments: the host answers for itself.", {}),
            handler=_host_capabilities,
        ),
        ToolSpec(
            name="list_primitives",
            description=(
                "List the Engine Primitives the Simulation Engine publishes in its Engine"
                " Capability Manifest. By default each entry is compact: its id, category,"
                " version and the names of its parameters. With include_schemas=true each entry"
                " also carries its full parameter schema, which makes the answer several times"
                " larger. A model reference in a ScenarioSpec names a primitive by its id."
            ),
            input_schema=_schema(
                "Every Engine Primitive of one category, compact or with its parameter schema.",
                {
                    "category": _names_property(
                        "Only the Engine Primitives of this category.", PrimitiveCategory
                    ),
                    "include_schemas": _flag_property(
                        "Include each primitive's full params_json_schema.",
                        default=False,
                    ),
                },
            ),
            handler=_list_primitives,
        ),
        ToolSpec(
            name="list_venues",
            description=(
                "List the Twin Venues the signed-in User may see, those the platform ships and"
                " their own: each with its id, version, name, kind and content digest. Narrow"
                " the list with venue_id or kind. Read one version in full with inspect_scene."
            ),
            input_schema=_schema(
                "The Twin Venues to list, all of them or some.",
                {
                    "venue_id": _text_property("Only the versions of the Twin Venue with this id."),
                    "kind": _names_property("Only the Twin Venues of this kind.", VenueKind),
                },
            ),
            handler=_list_venues,
        ),
        ToolSpec(
            name="list_constellations",
            description=(
                "List the Constellations the platform ships, each as a summary: its ref, name,"
                " bands, satellite count and Orbital Shells. Give ref to read one of them in"
                " full instead. A scenario names a constellation by its ref."
            ),
            input_schema=_schema(
                "Every Constellation as a summary, or one of them in full.",
                {
                    "ref": _text_property(
                        "The ref of one Constellation, as the list names it, to read it in full."
                    )
                },
            ),
            handler=_list_constellations,
        ),
        ToolSpec(
            name="list_plugins",
            description=(
                "List the Python Plugins a ScenarioSpec may bind on this host, each with its id,"
                " version, kind and the schema of its parameters; and, beside them, the algorithm"
                " benchmarks the comparison page runs. Narrow the plugins with kind."
            ),
            input_schema=_schema(
                "The Python Plugins to list, all of them or those of one kind.",
                {"kind": _names_property("Only the Python Plugins of this kind.", PluginKind)},
            ),
            handler=_list_plugins,
        ),
        ToolSpec(
            name="list_scenes",
            description=(
                "List the scenes saved in the scene library that the signed-in User may see:"
                " each with its id, name, the Twin Venue and version it runs in, and its content"
                " digest. Narrow the list with venue_id and venue_version. Read one in full with"
                " inspect_scene."
            ),
            input_schema=_schema(
                "The saved scenes to list, all of them or those of one Twin Venue.",
                {
                    "venue_id": _text_property(
                        "Only the scenes that run in the Twin Venue with this id."
                    ),
                    "venue_version": _text_property(
                        "Only the scenes that run in this version of the Twin Venue; give"
                        " venue_id with it."
                    ),
                },
            ),
            handler=_list_scenes,
        ),
        ToolSpec(
            name="inspect_scene",
            description=(
                "Read what the twin holds for the signed-in User: a saved scene by its"
                " bundle_id, and/or one version of a Twin Venue by venue_id and version. Give"
                " bundle_id, or venue_id with version, or both. What another User owns is not"
                " found."
            ),
            input_schema=_schema(
                "The scene and the Twin Venue version to read; at least one of them.",
                {
                    "bundle_id": _text_property("The id of a scene saved in the scene library."),
                    "venue_id": _text_property("The id of a Twin Venue, read with its version."),
                    "version": _text_property(
                        "The version of the Twin Venue to read; give venue_id with it."
                    ),
                },
            ),
            handler=_inspect_scene,
        ),
        ToolSpec(
            name="save_venue",
            description=(
                "Store one version of a Twin Venue. It belongs to the signed-in User, unless an"
                " Administrator stores it for the platform. A version already stored is never"
                " replaced (409). Only an Administrator may add a version to a venue of the"
                " platform (403). A Live Site is only ever read: a version that unlocks, shrinks"
                " or moves what belongs to it is refused (403 SITE_BOUNDARY_LOCKED)."
            ),
            input_schema=_schema(
                "The Twin Venue version to store.",
                {
                    "venue": _object_property(
                        "The Twin Venue as a document: venue_id, version, name, kind, bounds_m,"
                        " and its obstacles, scenery, routes and site_boundary."
                    )
                },
                required=("venue",),
            ),
            handler=_save_venue,
        ),
        ToolSpec(
            name="save_scene",
            description=(
                "Save a scene to the scene library for the signed-in User. A scene names one"
                " version of a Twin Venue by its content digest and holds the ScenarioSpec run in"
                " it. A scene that differs from one stored under the same bundle_id is saved"
                " under an id of its own. A scene that moves, switches off or otherwise changes"
                " a station of the venue's Live Site is refused (403 SITE_BOUNDARY_LOCKED)."
            ),
            input_schema=_schema(
                "The scene to save.",
                {
                    "bundle": _object_property(
                        "The scene as a document: bundle_id, name, venue (venue_id, version and"
                        " the sha256 of the Twin Venue version, as save_venue or inspect_scene"
                        " gave it), scenario, and timeline_actions where there are any."
                    )
                },
                required=("bundle",),
            ),
            handler=_save_scene,
        ),
        ToolSpec(
            name="validate_scene",
            description=(
                "Compile one ScenarioSpec without running it: the preview BuildPlan when it"
                " compiles, or the platform error that stopped it. An answer with valid=false is"
                " not a failed call. Compiles for the python_ref Engine Backend unless"
                " engine_backend names another."
            ),
            input_schema=_schema(
                "The ScenarioSpec to compile, and for which Engine Backend.",
                {
                    "scenario": _object_property("The ScenarioSpec as a document."),
                    "no_cache": _flag_property(
                        "Compile again rather than reuse a BuildPlan compiled earlier.",
                        default=False,
                    ),
                    "engine_backend": {
                        **_names_property(
                            "The Engine Backend to compile the scenario for.",
                            EngineBackendKind,
                        ),
                        "default": "python_ref",
                    },
                },
                required=("scenario",),
            ),
            handler=_validate_scene,
        ),
        ToolSpec(
            name="edit_scene",
            description=(
                "Estimate, take or follow up an edit of a Twin session's scene, by the session's"
                " id. mode=estimate (the default) answers at once with an estimate of the edit's"
                " effect: nothing is stored and no Job is made. mode=recompute takes the edit and"
                " queues its exact recomputation as a Job, answering with its job_id. mode=status"
                " reports how the recomputation of one edit stands, the newest when edit_seq is"
                " left out, and needs no edit. The two other modes need edit: the edit request,"
                " whose session_id is the session_id given here. An edit that would change what"
                " belongs to the venue's Live Site is refused (403 SITE_BOUNDARY_LOCKED)."
            ),
            input_schema=_schema(
                "What to do with one Twin session: estimate an edit, take it, or read the status"
                " of the recomputation of one.",
                {
                    "session_id": _text_property("The id of the Twin session."),
                    "mode": {
                        "type": "string",
                        "description": (
                            "estimate answers with an estimate at once; recompute takes the edit"
                            " and queues its exact recomputation; status reports the recomputation"
                            " of one edit and needs no edit."
                        ),
                        "enum": list(_EDIT_MODES),
                        "default": "estimate",
                    },
                    "edit": _object_property(
                        "The edit as a document: edit_seq (1 for the session's first edit, then"
                        " one more each time), base_run_id, edit_time_s and delta_patch; its"
                        " session_id is the session_id given here. Required unless mode is"
                        " status."
                    ),
                    "edit_seq": {
                        "type": "integer",
                        "description": (
                            "The number of the edit whose recomputation status reports; the"
                            " newest when left out."
                        ),
                        "minimum": 1,
                    },
                },
                required=("session_id",),
            ),
            handler=_edit_scene,
        ),
    )
    for tool in tools:
        server.register_tool(tool)
