"""How a route of the Digital Twin reads a request's identity.

The gateway's first routes answer a cookie-driven state-changing request that lacks the console's
``X-CSRF-Token`` with 401, and a test of those routes holds them to it. The routes of the Digital
Twin (ADR-0013) were specified to answer 403: such a request *is* identified — the cookie names a
signed-in user — and what it lacks is the token that says the request came from the console's own
page. This module is that rule, in the one place the twin, the realtime and the scheduler routes
share; the application's own credentials reading is passed in, as the application imports the
routers.

Either way the request is refused, and either way nothing it asked for is done.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Request

from wsim.contracts import UnauthenticatedError
from wsim.contracts.errors import ForbiddenError
from wsim.store.identity import UserRecord

__all__ = ["CSRF_HEADER", "NO_CREDENTIALS", "SESSION_COOKIE", "identified_user"]

#: The console's session cookie, as the application names it.
SESSION_COOKIE = "wsim_session"

#: The header the console's own pages send with a state-changing request.
CSRF_HEADER = "X-CSRF-Token"

#: The methods a request may change state with.
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: The one refusal a request without accepted credentials gets.
NO_CREDENTIALS = (
    "this request names no signed-in user: sign in, or present an access token as"
    " 'Authorization: Bearer <token>'"
)


def identified_user(
    request: Request,
    resolve_user: Callable[[Request], UserRecord | None],
    bearer_token: Callable[[Request], str | None],
) -> UserRecord:
    """The user a request's credentials name, or the typed refusal.

    A request that names no credentials, or credentials that identify nobody, is a 401
    :class:`~wsim.contracts.UnauthenticatedError` — before anything else about it is looked at. A
    state-changing request that relies on the session cookie is refused with 403
    :class:`~wsim.contracts.ForbiddenError` unless it carries :data:`CSRF_HEADER`, which only the
    console's own pages send; a request identifying itself by the bearer token needs no such
    header.
    """
    user = resolve_user(request)
    if user is None:
        raise UnauthenticatedError(NO_CREDENTIALS, details={"reason": "no_credentials"})
    if (
        request.method in UNSAFE_METHODS
        and bearer_token(request) is None
        and SESSION_COOKIE in request.cookies
        and not request.headers.get(CSRF_HEADER)
    ):
        raise ForbiddenError(
            f"a state-changing request that identifies itself by the {SESSION_COOKIE} cookie must"
            f" carry the {CSRF_HEADER} header, which only the console's own pages send",
            details={"reason": "csrf_header_missing", "header": CSRF_HEADER},
        )
    return user
