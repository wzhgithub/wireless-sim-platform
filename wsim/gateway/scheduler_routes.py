"""The administrator's routes for the job scheduler.

These are an Administrator's alone. Anyone else is refused with 403 ``FORBIDDEN`` — for a read of
the scheduler's state as for a change of it — and the gateway writes down each change made and
each refused attempt to make one, so that who paused the queue, who widened it and who ran a
diagnostic job can be read from the audit records afterwards.

Routes::

    GET   /api/v1/admin/scheduler                    the scheduler as it stands
    PATCH /api/v1/admin/scheduler                    how many jobs run at once; pause or resume
    POST  /api/v1/admin/scheduler/diagnostic-step    queue the smallest job there is

Pausing the scheduler leaves every job submitted from then on ``pending``; resuming it starts the
waiting jobs in the order they were submitted (``wsim.gateway.dispatch``). The call records each
job leaves through the six stages of the pipeline are read at ``/api/v1/twin/pipeline/events``.
"""

from collections.abc import Callable
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Request
from pydantic import Field, StrictBool, StrictInt, model_validator

from wsim.contracts import ForbiddenError, JobResponse, SchedulerControlPatch
from wsim.contracts.twin import TwinFrozenModel
from wsim.gateway import identity
from wsim.gateway.route_identity import UNSAFE_METHODS, identified_user
from wsim.gateway.service import GatewayService, SchedulerAdminStatus
from wsim.store.identity import UserRecord

__all__ = ["scheduler_router"]

_ADMIN_ONLY = "this route is an administrator's alone"

#: What an audit record calls a refused attempt on each of the routes that change something.
ACTION_OF = {
    "/api/v1/admin/scheduler": "scheduler_control",
    "/api/v1/admin/scheduler/diagnostic-step": "diagnostic_step",
}


class StrictSchedulerControlPatch(TwinFrozenModel):
    """What the scheduler may be asked to change, read strictly.

    The shared contract's model reads ``true`` as ``1`` and ``"yes"`` as ``true``, which is well
    enough for a document written by hand; on an administrator's route a limit that is a boolean,
    or a switch that is a string, is a mistake to be refused (400), not guessed at.
    """

    max_job_workers: StrictInt | None = Field(default=None, ge=1)
    paused: StrictBool | None = Field(default=None)

    @model_validator(mode="after")
    def _names_one_thing(self) -> Self:
        if self.max_job_workers is None and self.paused is None:
            raise ValueError("name max_job_workers or paused")
        return self


def scheduler_router(
    service: GatewayService,
    *,
    resolve_user: Callable[[Request], UserRecord | None],
    bearer_token: Callable[[Request], str | None],
) -> APIRouter:
    """The scheduler routes over ``service``, for Administrators (see the module docstring)."""
    router = APIRouter(prefix="/api/v1/admin")

    def administrator(request: Request) -> UserRecord:
        """The request's identified user, when they are an Administrator; else the 403.

        A request that would change something and comes from someone who is not an Administrator
        is written down before it is refused: who tried to pause the queue matters as much as who
        did. A read by an ordinary user is refused and not written down.
        """
        user = identified_user(request, resolve_user, bearer_token)
        if not user.is_admin:
            if request.method in UNSAFE_METHODS:
                service.record_audit(
                    user.user_id,
                    ACTION_OF[request.url.path],
                    identity.OUTCOME_FAILURE,
                    {"reason": "administrator_required"},
                )
            raise ForbiddenError(_ADMIN_ONLY, details={"reason": "administrator_required"})
        return user

    Administrator = Annotated[UserRecord, Depends(administrator)]

    @router.get(
        "/scheduler",
        response_model=SchedulerAdminStatus,
        summary="The job scheduler as it stands (administrator)",
    )
    def scheduler_status(_: Administrator) -> SchedulerAdminStatus:
        """How many jobs may run at once, whether the scheduler is paused, how many are pending and
        how many are running, and how many workers hold a job right now."""
        return service.scheduler_status()

    @router.patch(
        "/scheduler",
        response_model=SchedulerAdminStatus,
        summary="Set how many jobs run at once, or pause or resume the scheduler (administrator)",
    )
    def control_scheduler(
        actor: Administrator, body: StrictSchedulerControlPatch
    ) -> SchedulerAdminStatus:
        """``max_job_workers`` is from 1 to 32, and must be written as a number. ``paused`` true
        leaves new jobs pending; false starts the waiting jobs in the order they were submitted,
        and must be written as a boolean. A limit outside its range, a limit that is not a number
        or a switch that is not a boolean is a 400 and changes nothing. Every change is audited
        with what it changed from and to."""
        return service.control_scheduler(
            actor,
            SchedulerControlPatch(max_job_workers=body.max_job_workers, paused=body.paused),
        )

    @router.post(
        "/scheduler/diagnostic-step",
        response_model=JobResponse,
        status_code=202,
        summary="Queue the smallest job there is, to see the pipeline whole (administrator)",
    )
    def diagnostic_step(actor: Administrator) -> JobResponse:
        """A real job — one short run of two nodes — submitted as any job is, so that it passes
        through all six stages of the pipeline and leaves a call record for each. Its answer names
        the job; its records are read at ``/api/v1/twin/pipeline/events?job_id=…``."""
        return service.diagnostic_step(actor)

    return router
