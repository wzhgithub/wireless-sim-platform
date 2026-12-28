"""The four prompts the MCP server ships: the workflows an agent is walked through by name.

A prompt is text and nothing else. It is rendered from the arguments the caller sends and from
nothing on the host: it reads no job, no scene and no gateway, and keeps nothing from one
rendering to the next. What a prompt says of a tool is what the tool answers, so each step names
the tool, the arguments that matter and the fields to read, and stops there: the tool's own
description and schema say the rest.

Each prompt is two or three messages, the most needed first. A caller whose context budget cannot
hold them all is given the first of them whole by the server, and the first message alone carries
what is asked and where to start. The last message of every prompt is the same: how to read an
answer that failed, was cut, or was refused because of who asked or of what was asked.

An argument a prompt does not declare is ignored. A required argument that is blank, or that is
not text UTF-8 can carry, is refused with a ``SchemaValidationError``: the server then answers
with invalid parameters and the error's envelope, rather than rendering a prompt that says nothing
or failing inside the platform.
"""

from __future__ import annotations

from typing import Any

from wsim.contracts import FailureReasonCode, SchemaValidationError
from wsim.mcp import McpServer, PromptSpec

__all__ = ["register_builtin_prompts"]


# ---------------------------------------------------------------------------
# Reading the arguments
# ---------------------------------------------------------------------------


def _message(*paragraphs: str) -> dict[str, Any]:
    """One message of a prompt as MCP writes it: text for the model to read as the User's ask."""
    return {"role": "user", "content": {"type": "text", "text": "\n".join(paragraphs)}}


def _prose(*parts: str) -> str:
    """``parts`` as one paragraph: one space between them, however the source was wrapped."""
    return " ".join(parts)


def _sent(arguments: dict[str, str], name: str) -> str | None:
    """The argument ``name`` as it was sent, without the whitespace at either end.

    ``None`` when it was not sent, or says nothing. A value that is not text UTF-8 can carry is
    refused by name: it could not be written into a prompt, and sending one that held it would
    fail inside the platform, where the arguments alone are at fault.
    """
    value = arguments.get(name)
    if value is None or not value.strip():
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise SchemaValidationError(
            f"{name} must be text that UTF-8 can carry", details={"argument": name}
        ) from None
    return value.strip()


def _required(arguments: dict[str, str], name: str) -> str:
    """A required argument with something in it.

    The server refuses a call that leaves the argument out. One that sends it blank is refused
    here, by name: a prompt that asked for a venue of no name would send the agent nowhere.
    """
    value = _sent(arguments, name)
    if value is None:
        raise SchemaValidationError(
            f"{name} must be a non-empty string", details={"argument": name}
        )
    return value


def _optional(arguments: dict[str, str], name: str, otherwise: str) -> str:
    """An optional argument; ``otherwise`` is what the prompt says where it would have stood."""
    value = _sent(arguments, name)
    return otherwise if value is None else value


# ---------------------------------------------------------------------------
# What every prompt ends with, and what it says for an argument it was not given
# ---------------------------------------------------------------------------

_HOW_TO_READ_ANSWERS = _prose(
    "How to read every answer. A call that fails comes back with isError=true and an envelope:",
    "error_code, message, http_status, details and hint. Read the hint and correct the call; do",
    "not guess. What another User owns is not found for the signed-in User (404,",
    "RESOURCE_NOT_FOUND), whoever asks and whatever they already know; an Administrator reads",
    "everything. What belongs to a Live Site is only ever read: a change to it is refused with",
    "403 SITE_BOUNDARY_LOCKED. Report such a refusal; never work around it. An answer with",
    "truncated=true was cut to fit the context budget and carries a hint: follow the hint to ask",
    "for less, a page at a time.",
)

_NO_GOAL = _prose(
    "none was given with this prompt. Take it from what the User asks next, or ask what the",
    "simulation is to show",
)
_NO_VARIANT_GOAL = _prose(
    "not given. Change one thing at a time between the baseline and each variant, and say in the",
    "report what each variant changes",
)
_NO_WALK = _prose(
    "not named. Use the first walk of kind measured_walk among the venue's precomputed_fields,",
    "and say which one was used",
)
_NO_NODE = _prose(
    "not named. Use the node the User asks about; otherwise the one that step 2 shows losing the",
    "most packets",
)


# ---------------------------------------------------------------------------
# discover-and-plan
# ---------------------------------------------------------------------------

_DISCOVER_STEPS = "\n".join(
    (
        "Walk through these six tools in order, and read each answer before the next call:",
        _prose(
            "1. host_capabilities. What this host offers: how busy it is, which Engine Backends",
            "can run here, its tracers and its Scenario Presets. Later submissions may name only",
            "an engine_backend from this answer.",
        ),
        _prose(
            "2. list_primitives. The Engine Primitives the Simulation Engine publishes, each with",
            "its id and the names of its parameters. Ask for include_schemas only for the",
            "categories you will use: the full schemas make the answer several times larger. A",
            "ScenarioSpec names a primitive by its id.",
        ),
        _prose(
            "3. list_venues. The Twin Venues the signed-in User may see, each with its venue_id,",
            "version, name and kind. Read one in full with inspect_scene.",
        ),
        _prose(
            "4. list_constellations. The Constellations the platform ships, each as a summary;",
            "give ref to read one in full. A scenario names a constellation by its ref.",
        ),
        _prose(
            "5. list_plugins. The Python Plugins a ScenarioSpec may bind on this host, each with",
            "the schema of its parameters.",
        ),
        "6. validate_scene. Compile the ScenarioSpec you composed, without running it.",
    )
)

_AFTER_VALIDATION = "\n".join(
    (
        _prose(
            "What to make of the answers. validate_scene answers with the preview BuildPlan when",
            "the scenario compiles, and with valid=false and the platform error that stopped it",
            "otherwise. valid=false is not a failed call: read error_code, message and details,",
            "correct the field they name, and validate again.",
        ),
        _prose(
            "Only a scenario that validates is submitted: submit_simulation for one ScenarioSpec,",
            "submit_experiment for an ExperimentSpec that sweeps parameters or repeats seeds. Each",
            "answers at once with a job_id; follow it with wait_for_job, at most 60 seconds a",
            "call, again while timed_out is true. To compare the Runs afterwards, start from the",
            "run-and-compare prompt.",
        ),
        _prose(
            "Finish with a short plan: the Twin Venue or Constellation, the engine_backend, the",
            "primitives and plugins the scenario binds, and what the simulation is to show.",
        ),
    )
)


def _render_discover_and_plan(arguments: dict[str, str]) -> list[dict[str, Any]]:
    goal = _optional(arguments, "goal", _NO_GOAL)
    return [
        _message(
            _prose(
                "Plan a simulation on the wireless simulation platform before any Job is",
                "submitted. While you plan, change nothing on the host.",
                f"Goal: {goal}.",
            ),
            _DISCOVER_STEPS,
        ),
        _message(_AFTER_VALIDATION),
        _message(_HOW_TO_READ_ANSWERS),
    ]


# ---------------------------------------------------------------------------
# run-and-compare
# ---------------------------------------------------------------------------

_COMPARE_STEPS = "\n".join(
    (
        "1. Make the variant Runs. Choose the route that fits the change, or combine them:",
        _prose(
            "   - edit_scene, for a small change to the scene of a Twin session that the signed-in",
            "User has open in the Web Console. Send session_id, and an edit whose own session_id",
            "is the same: edit_seq, base_run_id, edit_time_s and delta_patch. With mode=recompute",
            "the edit is taken and its exact recomputation is queued as a Job.",
        ),
        _prose(
            "   - submit_simulation, for a ScenarioSpec you can write in full. Send an",
            "idempotency_key, so that a submission sent again never starts a second Job.",
        ),
        _prose(
            "   - submit_experiment, for an ExperimentSpec: the scenario runs once for each seed",
            "and each combination of its sweep.",
        ),
        "   Each answers at once with a job_id.",
        _prose(
            "2. wait_for_job. Follow each job_id until its Job has succeeded, failed or been",
            "cancelled. timeout_s is at most 60; timed_out=true means the Job is still running",
            "and the same call is to be made again, not that anything failed.",
        ),
        _prose(
            "3. compare_runs. Send the ids of the variant Runs as run_ids and the baseline as",
            "baseline_run_id. The answer holds the metrics of every Run and, for each variant,",
            "how far each of its metrics moved from the baseline's.",
        ),
        _prose(
            "4. open_in_viewport. Send kind=run and a Run's id as target_id for the link that",
            "opens its playback in the Web Console; url_path is relative to the origin the",
            "console is served from.",
        ),
    )
)

_WHICH_RUN_IS_WHICH = "\n".join(
    (
        _prose(
            "Which Run is which. A Run's id is the target_ref_id of the Job that made it, once",
            "that Job has succeeded. A single run makes one Run. An Experiment does not: once its",
            "Job has succeeded, target_ref_id is the Experiment's id and result.run_count says how",
            "many Runs it made, and no tool of this server lists their ids. A comparison made",
            "through this server alone needs each variant submitted with submit_simulation.",
        ),
        _prose(
            "Keep the comparison honest. Change one thing between the baseline and a variant. A",
            "Job that failed made no Run to compare: report its error_code instead.",
        ),
    )
)


def _render_run_and_compare(arguments: dict[str, str]) -> list[dict[str, Any]]:
    baseline = _required(arguments, "baseline_run_id")
    goal = _optional(arguments, "variant_goal", _NO_VARIANT_GOAL)
    return [
        _message(
            _prose(
                "Find what a change does on the wireless simulation platform: make variant Runs",
                "of a baseline Run and compare each with the baseline.",
                f"Baseline Run: {baseline}. What the variants are to show: {goal}.",
            ),
            _COMPARE_STEPS,
        ),
        _message(_WHICH_RUN_IS_WHICH),
        _message(_HOW_TO_READ_ANSWERS),
    ]


# ---------------------------------------------------------------------------
# calibrate-venue
# ---------------------------------------------------------------------------

_CALIBRATE_STEPS = "\n".join(
    (
        _prose(
            "1. inspect_scene. Send venue_id with the version of the venue, taken from",
            "list_venues. Read bounds_m, for the grid; precomputed_fields, where an entry of kind",
            "measured_walk is a walk the venue ships and one of kind ray_field a field computed",
            "before; and site_boundary, which says what belongs to the Live Site.",
        ),
        _prose(
            "2. compute_coverage. Send venue_id and a grid over bounds_m. Start with a coarse",
            "step_m: the answer is the whole field, and one too large for the context budget is",
            "cut to its first rows. The answer names the field with field_id and says how far it",
            "may be trusted in source and confidence_level.",
        ),
        _prose(
            "3. calibrate_field. Send a request with venue_id, field_id (the field just computed,",
            "or a ray_field the venue ships), asset_id (the walk) and asset_version (the version",
            "of the Twin Venue). The answer is the fitted line and its errors. uncalibrated_mae_db",
            "and uncalibrated_rmse_db are the errors before the calibration and held_out_mae_db",
            "and held_out_rmse_db the errors after it, each on readings the fit did not use;",
            "corrected_field_id names the corrected field. A calibration that does not lower the",
            "held-out error is no improvement: say so.",
        ),
        _prose(
            "4. recommend_stations. Send a request with the session_id of a Twin session that the",
            "signed-in User has open on the venue's scene. The answer says which base stations may",
            "be switched off, best first, while the scene stays covered. It is an estimate by a",
            "link budget, not the result of a Run.",
        ),
    )
)

_THE_LIVE_SITE = "\n".join(
    (
        _prose(
            "The Live Site. A venue whose site_boundary.has_live_site is true has real equipment,",
            "and the platform reads it and never commands it. Its nodes are listed in",
            "locked_node_ids and its obstacles in locked_obstacle_ids, and they are only ever",
            "read. Any change to them is refused with 403 SITE_BOUNDARY_LOCKED: moving or",
            "switching off a locked node, shrinking or moving what belongs to the Live Site, in",
            "save_venue, in save_scene or in an edit, or naming a locked station among the",
            "candidate_station_ids of recommend_stations. Do not work around the refusal.",
            "Recommend changes to planned stations, or additions beside what is locked, and report",
            "the locked ones as they are.",
        ),
        _prose(
            "Without a session. No tool of this server opens a Twin session. Without a session_id",
            "from the User, stop after step 3 and say that step 4 waits for one.",
        ),
    )
)


#: How each confidence level is to be read. The ``Data Origin`` of a value says what stands behind
#: it, and the level is the grade of a run's or a field's weakest input.
_CONFIDENCE_LEVELS = _prose(
    "measured_replay: every input came from measured traces. hybrid_calibrated: measured evidence",
    "mixed with modelled, or a model corrected by measurement. model_assumption: nothing measured",
    "contributes. extrapolated_or_fallback: a gap in the data was bridged by a clamp, a held value",
    "or a fallback model.",
)

_HOW_FAR_TO_TRUST_A_FIELD = _prose(
    "How far the numbers may be trusted. The Data Origin of a value says what stands behind it,",
    "and every Coverage Field carries a confidence_level.",
    _CONFIDENCE_LEVELS,
    "Give the confidence_level with every number you report, and never present an estimate as a",
    "measurement.",
)


def _render_calibrate_venue(arguments: dict[str, str]) -> list[dict[str, Any]]:
    venue = _required(arguments, "venue_id")
    walk = _optional(arguments, "asset_id", _NO_WALK)
    return [
        _message(
            _prose(
                "Calibrate the Coverage Field of a Twin Venue on the wireless simulation platform,",
                "changing nothing that belongs to the venue's Live Site.",
                f"Twin Venue: {venue}. Measured walk to calibrate against: {walk}.",
            ),
            _CALIBRATE_STEPS,
        ),
        _message(_THE_LIVE_SITE),
        _message(_HOW_FAR_TO_TRUST_A_FIELD),
        _message(_HOW_TO_READ_ANSWERS),
    ]


# ---------------------------------------------------------------------------
# diagnose-link-failure
# ---------------------------------------------------------------------------

_DIAGNOSE_STEPS = "\n".join(
    (
        _prose(
            "1. playback_query, with mode=meta. Read the shape of the Run: duration_s, window_ms,",
            "frame_count, engine_backend and confidence_level. nodes holds each node's role and",
            "position_m; events holds the moments its timeline marks: handovers, occlusions,",
            "interference, faults and control decisions.",
        ),
        _prose(
            "2. playback_query, with mode=frames. Ask for one page of at most 20 windows with",
            "limit, from from_idx, and follow next_from_idx to the pages after it. In the",
            "terminals of each frame read lost_packets, retransmissions, sinr_db, rsrp_dbm,",
            "queue_depth, occluded and serving_node_id, and note the windows in which the node",
            "lost packets. An answer marked truncated kept only the first of its windows: ask",
            "again with a smaller limit, from the window after the last one kept.",
        ),
        _prose(
            "3. playback_query, with mode=detail. Send window_idx of one of those windows and the",
            "node_id. The answer holds the node's packets one by one: for each packet that was",
            "not delivered read failure_reason with effective_sinr_db, rx_power_dbm,",
            "interference_dbm and noise_dbm.",
        ),
    )
)

#: The failure reasons by the class each belongs to, as the contract's own enumeration divides
#: them. The first class is decided in the Unified Per-Packet Adjudication Chain. A packet lost
#: for a reason of the second class never reaches the chain, so its radio quality says nothing of
#: the loss; the two are never read as one another (ADR-0006).
_ON_THE_RADIO_PATH = (
    FailureReasonCode.HEADER_SYNC_FAILED,
    FailureReasonCode.LOW_SINR,
    FailureReasonCode.CRC_FAILED,
    FailureReasonCode.JAMMING_DOMINANT,
)
_BEFORE_THE_RADIO_PATH = (
    FailureReasonCode.UNREGISTERED,
    FailureReasonCode.NO_ROUTE,
    FailureReasonCode.NO_SLOT,
    FailureReasonCode.HALF_DUPLEX_BLOCKED,
    FailureReasonCode.LINK_OUTAGE,
    FailureReasonCode.NODE_FAILED,
)
_IN_THE_INPUTS = (
    FailureReasonCode.DATA_GAP_UNAVAILABLE,
    FailureReasonCode.CONTROL_TIMEOUT_FALLBACK,
)


def _listed(reasons: tuple[FailureReasonCode, ...]) -> str:
    """The reasons as a prompt writes them: their codes, one after another."""
    return ", ".join(reason.value for reason in reasons)


_FAILURE_CLASSES = "\n".join(
    (
        _prose(
            "Read each failure_reason by its class, and never one class as another (ADR-0006). A",
            "packet is dropped for exactly one reason, and the reason says where to look:",
        ),
        _prose(
            "- On the radio path, decided in the Unified Per-Packet Adjudication Chain:",
            f"{_listed(_ON_THE_RADIO_PATH)}.",
            "The packet reached the receiver and was not decoded. Look at effective_sinr_db,",
            "rx_power_dbm and interference_dbm: a weak rx_power_dbm points to coverage, and a",
            "strong interference_dbm to interference or to a jammer.",
        ),
        _prose(
            "- Before the radio path, in the Logical Link, the schedule or the route:",
            f"{_listed(_BEFORE_THE_RADIO_PATH)}.",
            "The packet never reached the adjudication chain, so its radio quality says nothing",
            "about the loss. Check that a Logical Link joins the two nodes, that the schedule",
            "gives the sender a slot, that an interface is not asked to receive while it",
            "transmits, and whether a node failed. Do not tune radio parameters for these.",
        ),
        _prose(
            "- In the inputs of the run:",
            f"{_listed(_IN_THE_INPUTS)}.",
            "A Collected Data Asset had a gap, or a Control Policy Plugin did not answer in",
            "time. Check the data the scenario binds and the policies it runs.",
        ),
    )
)

_HOW_FAR_TO_TRUST_A_RUN = _prose(
    "How far the numbers may be trusted. The Data Origin of a value says what stands behind it,",
    "and a Run reports a confidence_level: the grade of its weakest input.",
    _CONFIDENCE_LEVELS,
    "With model_assumption, the loss is what a model predicts and not what was measured. Read",
    "confidence_level from the answer of step 1, give it with the diagnosis, and never present a",
    "modelled value as a measured one.",
)

_REPORT = _prose(
    "Report the node and the windows in which packets were lost; how many were lost for each",
    "failure reason; the class of failure and the values that show it; the confidence_level; and",
    "the next step. For a loss on the radio path that is a question of coverage, compute_coverage",
    "gives the Coverage Field over the Twin Venue. For a change between two Runs, compare_runs",
    "shows which metrics moved.",
)


def _render_diagnose_link_failure(arguments: dict[str, str]) -> list[dict[str, Any]]:
    run = _required(arguments, "run_id")
    node = _optional(arguments, "node_id", _NO_NODE)
    return [
        _message(
            _prose(
                "Find where and why a Run on the wireless simulation platform lost its packets.",
                "Read the Run in three tiers, from its shape to its packets, and stop as soon as",
                f"the cause is shown. Run: {run}. Node: {node}.",
            ),
            _DIAGNOSE_STEPS,
        ),
        _message(_FAILURE_CLASSES),
        _message(_HOW_FAR_TO_TRUST_A_RUN, _REPORT),
        _message(_HOW_TO_READ_ANSWERS),
    ]


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def _argument(name: str, description: str, *, required: bool) -> dict[str, Any]:
    """One argument of a prompt as ``prompts/list`` writes it."""
    return {"name": name, "description": description, "required": required}


def register_builtin_prompts(server: McpServer) -> None:
    """Register the four built-in prompts on ``server``.

    They are ``discover-and-plan``, ``run-and-compare``, ``calibrate-venue`` and
    ``diagnose-link-failure``, registered in the order an agent meets them: plan, run, calibrate
    and then read a run that lost packets. The order ``prompts/list`` answers in is the server's
    own, by name. Every call builds its prompts anew, so two servers share none, and a name
    already registered is refused as any other is.
    """
    prompts: tuple[PromptSpec, ...] = (
        PromptSpec(
            name="discover-and-plan",
            description=(
                "Discovers what the host, the Simulation Engine and the Twin Venues offer, then"
                " validates a ScenarioSpec without running it, before any Job is submitted. Give"
                " goal to say what the simulation is to show."
            ),
            arguments=(_argument("goal", "What the simulation is to show.", required=False),),
            render=_render_discover_and_plan,
        ),
        PromptSpec(
            name="run-and-compare",
            description=(
                "Makes variant Runs of a baseline Run, waits for them, compares each with the"
                " baseline and opens a Run in the Web Console. Needs the id of the baseline Run."
            ),
            arguments=(
                _argument(
                    "baseline_run_id", "The Run the variants are measured against.", required=True
                ),
                _argument("variant_goal", "What the variants are to show.", required=False),
            ),
            render=_render_run_and_compare,
        ),
        PromptSpec(
            name="calibrate-venue",
            description=(
                "Computes the Coverage Field of a Twin Venue, calibrates it against a measured walk"
                " the venue ships, and recommends which base stations may be switched off. Needs"
                " the venue; a walk may be named."
            ),
            arguments=(
                _argument(
                    "venue_id", "The Twin Venue whose Coverage Field is calibrated.", required=True
                ),
                _argument(
                    "asset_id",
                    "The measured walk to calibrate against, as the venue names it.",
                    required=False,
                ),
            ),
            render=_render_calibrate_venue,
        ),
        PromptSpec(
            name="diagnose-link-failure",
            description=(
                "Finds where and why a Run lost its packets, by reading its playback in three"
                " tiers and by the class of each failure reason. Needs the run; a node may be"
                " named."
            ),
            arguments=(
                _argument("run_id", "The Run whose lost packets are diagnosed.", required=True),
                _argument("node_id", "The node whose packets are read.", required=False),
            ),
            render=_render_diagnose_link_failure,
        ),
    )
    for prompt in prompts:
        server.register_prompt(prompt)
