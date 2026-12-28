"""The ``/api/v1/constellations/*`` routes of the Remote Job Gateway: the data of the Constellation
View (ADR-0015, "in the twin"; Q21).

What each route answers is in :mod:`wsim.gateway.constellation_view`; this module only carries
the HTTP. Every position comes from the engine's own mathematics of orbits, so the view and a run
never disagree about where a satellite is.

Credentials
-----------
As on every route of the gateway, a request presents the console's session cookie or an access
token as ``Authorization: Bearer <token>``. A request that names no credentials, or credentials
that identify nobody, is a 401. Both routes only read, so the CSRF token a state-changing request
carries is not asked for (``wsim.gateway.route_identity``). Any signed-in user may read the
constellations: they are the platform's, and name nobody's records.

Routes
------
::

    GET /api/v1/constellations                              the constellations the platform ships
    GET /api/v1/constellations/{constellation_ref}/view     one of them over a span of time

``constellation_ref`` names a shipped constellation as a run names it,
``constellation_id@version``. The view takes ``from_s``, ``to_s`` and ``step_s`` — the span of
simulation time in seconds and the step the instants are sampled at — and answers
:class:`~wsim.gateway.constellation_view.ConstellationView`.
"""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field

from wsim.contracts.twin import TwinFrozenModel
from wsim.gateway.constellation_view import (
    ConstellationSummary,
    ConstellationView,
    built_in_constellation,
    constellation_view_payload,
    list_constellations,
)
from wsim.gateway.route_identity import identified_user
from wsim.store.identity import UserRecord

__all__ = ["ConstellationListResponse", "constellation_router"]

#: The span a view is answered over when it names none: the first ten minutes of the simulation,
#: long enough to see the lowest shells move and short enough to answer at once.
DEFAULT_FROM_S = 0.0
DEFAULT_TO_S = 600.0
DEFAULT_STEP_S = 10.0


class ConstellationListResponse(TwinFrozenModel):
    """The constellations the platform ships, in the order it lists them."""

    constellations: tuple[ConstellationSummary, ...] = Field(min_length=1)


def constellation_router(
    *,
    resolve_user: Callable[[Request], UserRecord | None],
    bearer_token: Callable[[Request], str | None],
) -> APIRouter:
    """The routes of the Constellation View, reading a request's identity through the
    application's own reading of its credentials (see ``wsim.gateway.route_identity``)."""
    router = APIRouter(prefix="/api/v1/constellations")

    def identified(request: Request) -> UserRecord:
        """The request's identified user, or the typed refusal (see ``route_identity``)."""
        return identified_user(request, resolve_user, bearer_token)

    Reader = Annotated[UserRecord, Depends(identified)]

    @router.get(
        "",
        response_model=ConstellationListResponse,
        summary="The constellations the platform ships",
    )
    def list_them(_: Reader) -> ConstellationListResponse:
        """The four presets of ADR-0015, each as a run names it, with its orbital shells and the
        period of each."""
        return ConstellationListResponse(constellations=list_constellations())

    @router.get(
        "/{constellation_ref}/view",
        response_model=ConstellationView,
        summary="One constellation over a span of simulation time, for the Constellation View",
    )
    def view(
        _: Reader,
        request: Request,
        constellation_ref: str,
        from_s: float = DEFAULT_FROM_S,
        to_s: float = DEFAULT_TO_S,
        step_s: float = DEFAULT_STEP_S,
    ) -> Response:
        """Where every satellite of the constellation is at each sampled instant, every orbit as
        a line, the ``Feeder Station`` s, the park, and the ``Beam`` s of each shell.

        ``from_s`` and ``to_s`` bound the span of simulation time and ``step_s`` the instants
        sampled within it. A span that holds no instant is a 400, and so is a bound or a step that
        is not a finite number; a constellation the platform does not ship is a 404; a span and
        step whose answer would hold more positions than an answer carries is a 422 that names the
        least step that fits, refused before any instant is built.
        """
        json_bytes, gz_bytes = constellation_view_payload(
            built_in_constellation(constellation_ref), from_s, to_s, step_s
        )
        if "gzip" in request.headers.get("accept-encoding", "").lower():
            return Response(
                content=gz_bytes,
                media_type="application/json",
                headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
            )
        return Response(
            content=json_bytes,
            media_type="application/json",
            headers={"Vary": "Accept-Encoding"},
        )

    return router
