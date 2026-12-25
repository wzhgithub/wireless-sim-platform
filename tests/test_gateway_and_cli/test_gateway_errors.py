"""Seam S5 — every failure of the Remote Job Gateway is an ``ErrorEnvelope`` at its exact status.

The matrix: missing job / run / preset → 404, a preset version registered again with other
content → 409, a semantically invalid scenario → 422 with the compiler's own violation code, a
malformed request → 400 — and, for every class of the frozen error hierarchy, its declared status.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from plugins_examples import per_target_marl_power_manifest
from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    PresetSummary,
    ResourceNotFoundError,
    ScenarioPreset,
    ScenarioSpec,
    SemanticValidationError,
    SingleWriterConflictError,
    TriggerKind,
    TriggerPolicy,
    TriggerPolicyViolationError,
    WsimError,
    sha256_canonical,
)
from wsim.gateway import ASGITransport, GatewayClient, GatewayService, create_gateway_app
from wsim.store import SqliteArtifactStore

from .support import (
    LENIENT_MS,
    ScenarioBuilder,
    control_binding,
    jammed_link,
    lenient_hop,
    make_access_token,
    measured_link,
    ordinary_user,
    plain_link,
    register_link_asset,
    terminal_profile,
    with_control,
)

#: The frozen error hierarchy, spelled out: every code and the status its class declares.
EXPECTED_STATUS = {
    "SCHEMA_VALIDATION_ERROR": 400,
    "RESOURCE_NOT_FOUND": 404,
    "UNAUTHENTICATED": 401,
    "FORBIDDEN": 403,
    "SITE_BOUNDARY_LOCKED": 403,
    "ARTIFACT_INTEGRITY_ERROR": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "SEMANTIC_VALIDATION_ERROR": 422,
    "CAPABILITY_MISMATCH": 422,
    "CHANNEL_AUTHORITY_CONFLICT": 422,
    "TRIGGER_POLICY_VIOLATION": 422,
    "SINGLE_WRITER_CONFLICT": 422,
    "STAGE_DAG_CYCLE": 422,
    "PRESET_MERGE_ERROR": 422,
    "DATA_GAP_FAIL_FAST": 422,
    "OUT_OF_RANGE_FAIL_FAST": 422,
    "WSIM_ERROR": 500,
    "ENGINE_EXECUTION_ERROR": 500,
    "ENGINE_UNAVAILABLE": 503,
    "CONTROL_TIMEOUT": 504,
}


@pytest.fixture
def raw(service: GatewayService) -> Iterator[httpx.Client]:
    """Plain HTTP over the gateway application, presenting an ordinary signed-in user's token:
    the status codes and bodies as sent, for requests that carry accepted credentials."""
    headers = {
        "Authorization": f"Bearer {make_access_token(service.store, ordinary_user(service.store))}"
    }
    with httpx.Client(
        transport=ASGITransport(create_gateway_app(service=service)),
        base_url="http://gateway",
        headers=headers,
    ) as client:
        yield client


@pytest.fixture
def violations(store: SqliteArtifactStore) -> dict[str, tuple[ScenarioSpec, type[WsimError]]]:
    """Four scenarios the compiler must refuse, each with the violation that stops it."""
    # The traces belong to the ordinary user these tests present their requests as: an
    # asset without an owner is an administrator's alone under the Web Console's rule,
    # and what these tests exercise is the compiler's violations, not asset ownership.
    researcher = ordinary_user(store)
    scalar = register_link_asset(store, "scalar-sinr")
    store.claim_asset_owner(scalar.asset_id, scalar.version, researcher.user_id)
    loss = register_link_asset(store, "loss-trace")
    store.claim_asset_owner(loss.asset_id, loss.version, researcher.user_id)
    marl = per_target_marl_power_manifest().model_copy(update={"timeout_ms": LENIENT_MS})
    return {
        # A scalar SINR trace under co-channel jamming: ΔPSD is undefined without S(t).
        "scalar-sinr+jammer": (
            measured_link(ChannelAuthorityMode.MEASURED_SINR_TRACE, scalar),
            ChannelAuthorityConflictError,
        ),
        # A measured loss trace under a synthetic propagation model: the loss would count twice.
        "double-counted-loss": (
            measured_link(ChannelAuthorityMode.MEASURED_LOSS_TRACE, loss, with_jammer=False),
            ChannelAuthorityConflictError,
        ),
        # Two controllers that both own the frequency knob over the whole scenario.
        "single-writer": (
            with_control(
                jammed_link(),
                control_binding("hop-north", lenient_hop()),
                control_binding("hop-south", lenient_hop()),
            ),
            SingleWriterConflictError,
        ),
        # A control policy asked to fire on every packet reception.
        "per-packet-trigger": (
            with_control(
                jammed_link(),
                control_binding(
                    "marl-power",
                    marl,
                    trigger=TriggerPolicy(
                        kind=TriggerKind.WINDOWED_EVENT,
                        event_kind="on_packet_rx",
                        min_cooldown_ms=100.0,
                    ),
                ),
            ),
            TriggerPolicyViolationError,
        ),
    }


def error_classes(frozen_only: bool = False) -> list[type[WsimError]]:
    """Every class of the domain error hierarchy — of the frozen contracts when ``frozen_only``."""
    classes: list[type[WsimError]] = []

    def visit(base: type[WsimError]) -> None:
        for subclass in base.__subclasses__():
            if not frozen_only or subclass.__module__ == WsimError.__module__:
                classes.append(subclass)
            visit(subclass)

    visit(WsimError)
    return [WsimError, *classes]


def assert_envelope(response: httpx.Response, status: int, error_code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert set(body) == {"error_code", "message", "details"}
    assert body["error_code"] == error_code
    assert isinstance(body["message"], str) and body["message"]
    return body


# --------------------------------------------------------------------------
# 404 — resources the store does not hold
# --------------------------------------------------------------------------


def test_a_missing_job_or_run_is_a_404_resource_not_found(raw: httpx.Client) -> None:
    for path in ("/api/v1/jobs/job-nowhere", "/api/v1/runs/run-nowhere"):
        assert_envelope(raw.get(path), 404, "RESOURCE_NOT_FOUND")
    assert_envelope(raw.get("/api/v1/runs/run-nowhere/metrics"), 404, "RESOURCE_NOT_FOUND")
    assert_envelope(raw.post("/api/v1/runs/run-nowhere/reproduce"), 404, "RESOURCE_NOT_FOUND")


def test_a_scenario_naming_an_unknown_preset_is_not_found(
    raw: httpx.Client, gateway: GatewayClient
) -> None:
    scenario = (
        ScenarioBuilder("orphan", duration_s=0.2)
        .with_preset(ScenarioPreset(preset_id="no-such-preset", version="1.0.0"))
        .build()
    )
    payload = {"scenario": scenario.model_dump(mode="json")}

    validation = raw.post("/api/v1/validate", json=payload)
    submitted = raw.post("/api/v1/jobs", json={"job_kind": "single_run", **payload})

    # Validation reports the reason; submission is refused with it.
    assert validation.status_code == 200
    assert validation.json()["valid"] is False
    assert validation.json()["error"]["error_code"] == "RESOURCE_NOT_FOUND"
    assert "no-such-preset@1.0.0" in validation.json()["error"]["message"]
    assert_envelope(submitted, 404, "RESOURCE_NOT_FOUND")
    assert submitted.json() == validation.json()["error"]
    with pytest.raises(ResourceNotFoundError, match="no-such-preset"):
        gateway.submit_scenario(scenario)


def test_an_experiment_with_an_unknown_baseline_run_is_not_found(raw: httpx.Client) -> None:
    experiment = {
        "experiment_id": "orphan-baseline",
        "scenario": plain_link().model_dump(mode="json"),
        "baseline_run_id": "run-nowhere",
    }

    body = assert_envelope(
        raw.post("/api/v1/jobs", json={"job_kind": "experiment", "experiment": experiment}),
        404,
        "RESOURCE_NOT_FOUND",
    )

    assert body["details"]["run_id"] == "run-nowhere"


# --------------------------------------------------------------------------
# 409 — a preset version that would change
# --------------------------------------------------------------------------


def test_a_preset_version_registered_again_with_other_content_is_a_409(
    raw: httpx.Client,
) -> None:
    preset = ScenarioPreset(
        preset_id="tests.terminal", version="1.0.0", node_profiles={"terminal": terminal_profile()}
    )
    summary = PresetSummary(
        preset_id="tests.terminal", version="1.0.0", sha256=sha256_canonical(preset)
    )

    created = raw.post("/api/v1/presets", json={"preset": preset.model_dump(mode="json")})
    again = raw.post("/api/v1/presets", json={"preset": preset.model_dump(mode="json")})
    changed = preset.model_copy(
        update={"node_profiles": {"terminal": terminal_profile(tx_power_dbm=1.0)}}
    )
    refused = raw.post("/api/v1/presets", json={"preset": changed.model_dump(mode="json")})

    assert created.status_code == 201
    assert created.json() == summary.model_dump(mode="json")
    assert again.status_code == 201 and again.json() == created.json()  # same content, same preset
    body = assert_envelope(refused, 409, "ARTIFACT_INTEGRITY_ERROR")
    assert body["details"]["reason"] == "immutable_version_conflict"
    # What the store holds is still the version that was registered first.
    listed = [PresetSummary.model_validate(item) for item in raw.get("/api/v1/presets").json()]
    assert listed == [summary]


# --------------------------------------------------------------------------
# 422 — the scenario compiler's own violations
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["scalar-sinr+jammer", "double-counted-loss", "single-writer", "per-packet-trigger"],
)
def test_a_semantically_invalid_scenario_is_refused_with_the_compilers_violation(
    raw: httpx.Client,
    gateway: GatewayClient,
    violations: dict[str, tuple[ScenarioSpec, type[WsimError]]],
    name: str,
) -> None:
    scenario, error_class = violations[name]
    payload = {"scenario": scenario.model_dump(mode="json")}

    validation = raw.post("/api/v1/validate", json=payload)
    submitted = raw.post("/api/v1/jobs", json={"job_kind": "single_run", **payload})

    # Validation reports the violation in its envelope; submission is refused with the same one.
    assert validation.status_code == 200
    assert validation.json()["valid"] is False and validation.json()["build_plan"] is None
    assert validation.json()["error"]["error_code"] == error_class.error_code
    assert_envelope(submitted, 422, error_class.error_code)
    assert submitted.json() == validation.json()["error"]
    with pytest.raises(SemanticValidationError) as raised:
        gateway.submit_scenario(scenario)
    assert type(raised.value) is error_class and raised.value.http_status == 422


# --------------------------------------------------------------------------
# 400 — requests that are not what the endpoint expects
# --------------------------------------------------------------------------


def test_a_payload_that_is_not_the_request_model_is_a_400_schema_validation_error(
    raw: httpx.Client,
) -> None:
    valid = plain_link().model_dump(mode="json")
    cases: list[tuple[str | dict[str, Any], str | None]] = [
        ("{not json", "body"),
        ("", "body"),
        ({"job_kind": "single_run"}, "a single_run job needs a scenario"),
        ({"job_kind": "teleport", "scenario": valid}, "job_kind"),
        ({"job_kind": "single_run", "scenario": "a link"}, "scenario"),
        ({"job_kind": "single_run", "scenario": valid, "surprise": True}, "surprise"),
    ]
    for body, expected in cases:
        response = raw.post(
            "/api/v1/jobs",
            content=body if isinstance(body, str) else None,
            json=None if isinstance(body, str) else body,
            headers={"content-type": "application/json"},
        )
        envelope = assert_envelope(response, 400, "SCHEMA_VALIDATION_ERROR")
        assert expected in envelope["message"], (body, envelope["message"])


def test_a_scenario_file_field_of_the_wrong_type_is_a_400(raw: httpx.Client) -> None:
    scenario = plain_link().model_dump(mode="json")

    envelope = assert_envelope(
        raw.post("/api/v1/validate", json={"scenario": {**scenario, "duration_s": "long"}}),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )

    assert envelope["details"]["errors"][0]["loc"] == ["body", "scenario", "duration_s"]


def test_a_preset_that_is_not_a_preset_is_a_400(raw: httpx.Client) -> None:
    envelope = assert_envelope(
        raw.post("/api/v1/presets", json={"preset": {"preset_id": "only-a-name"}}),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )

    assert envelope["details"]["errors"][0]["loc"] == ["body", "preset", "version"]


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"job_kind": "single_run", "parent_run_id": "run-x"}, "needs a scenario"),
        ({"job_kind": "experiment"}, "needs an experiment"),
        ({"job_kind": "reproduce"}, "needs parent_run_id"),
    ],
    ids=["single_run", "experiment", "reproduce"],
)
def test_a_request_of_the_wrong_shape_for_its_job_kind_is_a_400(
    raw: httpx.Client, body: dict[str, Any], reason: str
) -> None:
    envelope = assert_envelope(raw.post("/api/v1/jobs", json=body), 400, "SCHEMA_VALIDATION_ERROR")

    assert envelope["details"]["reason"] == "payload_does_not_match_job_kind"
    assert envelope["details"]["job_kind"] == body["job_kind"]
    assert reason in envelope["message"]


# --------------------------------------------------------------------------
# The whole hierarchy, and what was not supposed to happen
# --------------------------------------------------------------------------


def test_every_domain_error_is_answered_at_its_declared_status_with_its_envelope(
    service: GatewayService,
) -> None:
    app = create_gateway_app(service=service)

    @app.get("/api/v1/probe/{error_code}")
    def probe(error_code: str) -> None:
        error_class = next(cls for cls in error_classes() if cls.error_code == error_code)
        raise error_class(f"probe of {error_code}", details={"probe": True})

    with httpx.Client(transport=ASGITransport(app), base_url="http://gateway") as raw:
        frozen = {cls.error_code: cls.http_status for cls in error_classes(frozen_only=True)}
        assert frozen == EXPECTED_STATUS
        # The handler is not a table of codes: any WsimError, from any module, uses its status.
        declared = {cls.error_code: cls.http_status for cls in error_classes()}
        for error_code, status in declared.items():
            response = raw.get(f"/api/v1/probe/{error_code}")
            assert response.status_code == status, error_code
            assert response.json() == {
                "error_code": error_code,
                "message": f"probe of {error_code}",
                "details": {"probe": True},
            }


def test_an_unexpected_exception_is_a_500_envelope_and_an_unknown_route_a_404_envelope(
    service: GatewayService,
) -> None:
    app = create_gateway_app(service=service)

    @app.get("/api/v1/explode")
    def explode() -> None:
        raise RuntimeError("boom")

    with httpx.Client(transport=ASGITransport(app), base_url="http://gateway") as raw:
        blown_up = assert_envelope(raw.get("/api/v1/explode"), 500, "WSIM_ERROR")
        assert_envelope(raw.get("/api/v1/nowhere"), 404, "RESOURCE_NOT_FOUND")
        # /jobs serves GET and POST; a method it does not serve is a 405 (and 401 before that,
        # since every route needs an identified user — hence DELETE on it).
        assert_envelope(raw.delete("/api/v1/jobs"), 405, "HTTP_405")

    assert blown_up["message"] == "RuntimeError: boom"
    assert blown_up["details"]["exception"] == "RuntimeError"
