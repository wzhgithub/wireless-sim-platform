"""``GatewayClient`` — the typed client of the Remote Job Gateway (the authoring host's half).

From a DGX Spark workstation, an LLM Agent or a script, this is everything the remote side of the
dual-host flow needs: ask what the compute host is and can do, register presets, validate a
scenario, submit jobs, follow them to the end, and read back runs, metrics and reproductions — in
the frozen gateway models, with no HTTP to deal with::

    with GatewayClient("https://compute-host:8000") as gateway:
        gateway.capabilities()
        job = gateway.submit_experiment(spec, idempotency_key="sweep-42")
        finished = gateway.wait_for_job(job.job_id)

One client, two ways to reach the gateway. ``base_url`` talks to a live server over HTTPS — one
started with ``wsim gateway serve``. ``client`` takes any ``httpx.Client`` instead, and
:meth:`GatewayClient.over_asgi` builds one that is served by the application in the same process
(through :class:`~wsim.gateway.ASGITransport`): no socket, no port to race for, which is how the
gateway is exercised without flakiness.

Trust
-----
The gateway speaks HTTPS only, with a certificate an administrator configured or a self-signed one
the platform generated — ``wsim gateway serve`` prints the certificate's path at start-up. A
client verifies the gateway the way a browser would trust the same deployment: point it at a
certificate-authority file, with ``verify=<path>`` or by setting ``WSIM_GATEWAY_CA_FILE`` to the
path the gateway printed (the ``wsim`` commands pick the variable up). Without either, the client
verifies against the system's certificate store — which does not know a self-signed certificate,
so a self-signed deployment is reached by passing its certificate as the authority.

Errors
------
A response that is an :class:`~wsim.contracts.ErrorEnvelope` is raised as the typed
:class:`~wsim.contracts.WsimError` it records — the same class the gateway raised — so a caller
handles a remote failure exactly as a local one. A gateway that cannot be reached is a
:class:`GatewayUnreachableError`; a job that does not finish in time a
:class:`GatewayWaitTimeoutError`.
"""

from __future__ import annotations

import os
import ssl
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel
from starlette.types import ASGIApp

from wsim.contracts import (
    EngineCapabilityManifest,
    ErrorEnvelope,
    ExperimentSpec,
    HealthResponse,
    JobKind,
    JobResponse,
    JobStatus,
    JobSubmitRequest,
    PresetSummary,
    ReplayMode,
    RunManifest,
    RunMetricsResponse,
    ScenarioPreset,
    ScenarioSpec,
    ValidateResponse,
    WsimError,
)
from wsim.gateway.asgi import ASGITransport
from wsim.scheduler import error_from_envelope

__all__ = [
    "DEFAULT_GATEWAY_URL",
    "GATEWAY_CA_FILE_ENV",
    "TERMINAL_JOB_STATUSES",
    "TOKEN_ENV",
    "GatewayClient",
    "GatewayUnreachableError",
    "GatewayWaitTimeoutError",
]

#: Gateway the client talks to unless told otherwise: one started by ``wsim gateway serve``.
DEFAULT_GATEWAY_URL = "https://127.0.0.1:8000"

#: Environment variable naming a certificate-authority file the client verifies the gateway
#: against, when set — how the ``wsim`` commands trust a self-signed deployment.
GATEWAY_CA_FILE_ENV = "WSIM_GATEWAY_CA_FILE"

#: Environment variable naming the access token a user generated for their command line in the
#: console; set, it is sent as ``Authorization: Bearer <token>`` with every request.
TOKEN_ENV = "WSIM_GATEWAY_TOKEN"

#: A job in one of these states will not change again.
TERMINAL_JOB_STATUSES = frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED})

_API = "/api/v1"


class GatewayUnreachableError(WsimError):
    """The gateway could not be reached, or answered something that is not a gateway response."""

    error_code = "GATEWAY_UNREACHABLE"
    http_status = 502


class GatewayWaitTimeoutError(WsimError):
    """A job did not reach a terminal state within the time the caller allowed."""

    error_code = "GATEWAY_WAIT_TIMEOUT"
    http_status = 504


class GatewayClient:
    """The Remote Job Gateway's ``/api/v1`` API as typed method calls; see the module docstring."""

    def __init__(
        self,
        base_url: str = DEFAULT_GATEWAY_URL,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_s: float = 30.0,
        client: httpx.Client | None = None,
        verify: str | Path | None = None,
        token: str | None = None,
    ) -> None:
        """
        ``client`` is an ``httpx.Client`` to send every request with; otherwise one is built for
        ``base_url`` — over ``transport`` when given, else over HTTPS — with ``timeout_s`` per
        request. ``verify`` is a certificate-authority file (PEM) the gateway's certificate is
        verified against; when it is not given, ``WSIM_GATEWAY_CA_FILE`` names one if it is set,
        and otherwise the client verifies against the system's certificate store, as a browser
        does. ``token`` is the access token sent as ``Authorization: Bearer <token>`` with every
        request; when it is not given, ``WSIM_GATEWAY_TOKEN`` names one if it is set. A request
        without accepted credentials is the gateway's 401 ``UNAUTHENTICATED``, raised as the same
        typed error.
        """
        self._owned = client is None
        self._token = token if token is not None else os.environ.get(TOKEN_ENV) or None
        self._client = (
            client
            if client is not None
            else httpx.Client(
                base_url=base_url.rstrip("/"),
                transport=transport,
                timeout=timeout_s,
                verify=_verification(verify),
            )
        )

    @classmethod
    def over_asgi(cls, app: ASGIApp, *, token: str | None = None) -> GatewayClient:
        """A client served by ``app`` in this process — the gateway without a network."""
        return cls(transport=ASGITransport(app), token=token)

    def __enter__(self) -> GatewayClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Release the underlying connection pool; a client supplied by the caller is left open."""
        if self._owned:
            self._client.close()

    # -- the host ----------------------------------------------------------------

    def health(self) -> HealthResponse:
        return HealthResponse.model_validate(self._get("/health"))

    def capabilities(self) -> EngineCapabilityManifest:
        return EngineCapabilityManifest.model_validate(self._get("/capabilities"))

    # -- presets -----------------------------------------------------------------

    def list_presets(self) -> list[PresetSummary]:
        return [PresetSummary.model_validate(item) for item in self._get("/presets")]

    def register_preset(self, preset: ScenarioPreset) -> PresetSummary:
        """Register a ``Scenario Preset`` version (idempotent for the same content)."""
        return PresetSummary.model_validate(self._post("/presets", {"preset": preset}))

    # -- validation --------------------------------------------------------------

    def validate(self, scenario: ScenarioSpec, *, no_cache: bool = False) -> ValidateResponse:
        """Dry-run compilation on the gateway: the preview plan, or why the scenario is invalid."""
        return ValidateResponse.model_validate(
            self._post("/validate", {"scenario": scenario, "no_cache": no_cache})
        )

    # -- jobs ----------------------------------------------------------------------

    def submit_job(
        self, request: JobSubmitRequest, *, idempotency_key: str | None = None
    ) -> JobResponse:
        """Submit ``request`` as a job; with a key, resending it returns the same job."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else {}
        return JobResponse.model_validate(self._post("/jobs", request, headers=headers))

    def submit_scenario(
        self,
        scenario: ScenarioSpec,
        *,
        no_cache: bool = False,
        idempotency_key: str | None = None,
        submitted_host: str | None = None,
    ) -> JobResponse:
        """Submit one run of ``scenario``."""
        return self.submit_job(
            JobSubmitRequest(
                **_submission(
                    JobKind.SINGLE_RUN, submitted_host, scenario=scenario, no_cache=no_cache
                )
            ),
            idempotency_key=idempotency_key,
        )

    def submit_experiment(
        self,
        experiment: ExperimentSpec,
        *,
        no_cache: bool = False,
        idempotency_key: str | None = None,
        submitted_host: str | None = None,
    ) -> JobResponse:
        """Submit an ``ExperimentSpec``: its whole sweep runs on the gateway."""
        return self.submit_job(
            JobSubmitRequest(
                **_submission(
                    JobKind.EXPERIMENT, submitted_host, experiment=experiment, no_cache=no_cache
                )
            ),
            idempotency_key=idempotency_key,
        )

    def get_job(self, job_id: str) -> JobResponse:
        """The current state of a job."""
        return JobResponse.model_validate(self._get(f"/jobs/{job_id}"))

    def wait_for_job(
        self, job_id: str, *, timeout_s: float = 3600.0, poll_interval_s: float = 0.1
    ) -> JobResponse:
        """Poll a job until it reaches a terminal state and return it.

        Raises :class:`GatewayWaitTimeoutError` if it has not after ``timeout_s`` seconds; the job
        itself keeps running on the gateway.
        """
        if timeout_s <= 0.0 or poll_interval_s <= 0.0:
            raise ValueError("timeout_s and poll_interval_s must be positive")
        deadline = time.monotonic() + timeout_s
        while True:
            job = self.get_job(job_id)
            if job.status in TERMINAL_JOB_STATUSES:
                return job
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0.0:
                raise GatewayWaitTimeoutError(
                    f"job {job_id!r} is still {job.status.value} after {timeout_s:g} s",
                    details={"job_id": job_id, "status": job.status.value, "timeout_s": timeout_s},
                )
            time.sleep(min(poll_interval_s, remaining_s))

    def reproduce(
        self,
        run_id: str,
        *,
        replay_mode: ReplayMode = ReplayMode.ACTION_LOG_REPLAY,
        idempotency_key: str | None = None,
        submitted_host: str | None = None,
    ) -> JobResponse:
        """Submit a job that reproduces run ``run_id`` in ``replay_mode``."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else {}
        request: dict[str, Any] = {"replay_mode": replay_mode}
        if submitted_host is not None:
            request["submitted_host"] = submitted_host
        return JobResponse.model_validate(
            self._post(f"/runs/{run_id}/reproduce", request, headers=headers)
        )

    # -- runs ---------------------------------------------------------------------

    def get_run(self, run_id: str) -> RunManifest:
        """The ``RunManifest`` of a run."""
        return RunManifest.model_validate(self._get(f"/runs/{run_id}")["manifest"])

    def get_run_metrics(self, run_id: str) -> RunMetricsResponse:
        """The metrics and analyzer reports of a run."""
        return RunMetricsResponse.model_validate(self._get(f"/runs/{run_id}/metrics"))

    # -- transport ----------------------------------------------------------------

    def _get(self, path: str) -> Any:
        return _body(self._request("GET", path))

    def _post(self, path: str, payload: Any, *, headers: dict[str, str] | None = None) -> Any:
        return _body(self._request("POST", path, json=_wire(payload), headers=headers))

    def _request(self, method: str, path: str, **options: Any) -> httpx.Response:
        headers = dict(options.pop("headers", None) or {})
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            return self._client.request(method, f"{_API}{path}", headers=headers, **options)
        except httpx.TransportError as error:
            raise GatewayUnreachableError(
                f"gateway at {str(self._client.base_url)!r} could not be reached:"
                f" {type(error).__name__}: {error}",
                details={"base_url": str(self._client.base_url), "method": method, "path": path},
            ) from error


def _verification(verify: str | Path | None) -> ssl.SSLContext:
    """The TLS verification the client runs with: the CA file it was given, else the one
    ``WSIM_GATEWAY_CA_FILE`` names, else the system's certificate store."""
    named = verify if verify is not None else os.environ.get(GATEWAY_CA_FILE_ENV) or None
    if named is None:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=str(named))


def _body(response: httpx.Response) -> Any:
    """The JSON body of a successful response; otherwise the typed error the gateway reported."""
    if response.status_code < 400:
        return response.json()
    try:
        envelope = ErrorEnvelope.model_validate(response.json())
    except ValueError as error:
        raise GatewayUnreachableError(
            f"gateway answered HTTP {response.status_code} without an error envelope:"
            f" {response.text[:200]!r}",
            details={"status_code": response.status_code},
        ) from error
    raise error_from_envelope(envelope)


def _wire(payload: Any) -> Any:
    """``payload`` as JSON data: a request model, or a mapping whose values may hold one."""
    if isinstance(payload, BaseModel):
        return payload.model_dump(mode="json")
    if isinstance(payload, dict):
        return {key: _wire(value) for key, value in payload.items()}
    return payload


def _submission(kind: JobKind, submitted_host: str | None, **payload: Any) -> dict[str, Any]:
    """Fields of a ``JobSubmitRequest``; the authoring host is the model's default when unnamed."""
    fields: dict[str, Any] = {"job_kind": kind, **payload}
    if submitted_host is not None:
        fields["submitted_host"] = submitted_host
    return fields
