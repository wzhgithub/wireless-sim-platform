"""The Web Console's pages: the built front end the gateway serves at the root.

The console is a React project in ``web/`` next to the ``wsim`` package; building it writes
the products the gateway serves to ``web/static/`` (:func:`default_console_directory`), and
that directory is committed with the sources so that the platform runs where Node.js is not
installed. ``web/`` itself is not what is served: its own ``index.html`` is the development
page and refers to TypeScript sources a browser cannot run. :func:`add_console` mounts the build
directory on an application when it exists, and :func:`add_security_headers` puts the four
security headers of a self-contained console on every response.

What the pages require of a request
-----------------------------------
Nothing. The pages are static files that reveal nothing about the platform's records — the
API behind them requires an identified user already, and the console asks its visitor to
sign in when that API answers 401 — so the gateway serves them without a session. The
interactive documentation pages under ``/docs`` keep their own rule (an administrator's
alone), and every ``/api/`` route keeps requiring credentials.

Routing rules
-------------
* ``GET /`` answers the build's ``index.html``;
* an unknown path asked for as HTML (its ``Accept`` names ``text/html``) falls back to the
  index, so the console's own routing works — a deep link such as ``/jobs/<id>`` is a
  console route, not a file;
* any other path that names no file in the build is a 404, in the same ``ErrorEnvelope``
  shape every other refusal uses;
* no path whose first segment is ``api`` is ever answered from the build directory, not even
  a file literally named ``api``: the gateway's API lives at ``/api/*`` and a future version
  of it must never be shadowed by a front-end file;
* a path is resolved against the build directory and served only when it stays inside it, so
  ``..`` segments and absolute escapes name no file outside the console.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

__all__ = [
    "CONTENT_SECURITY_POLICY",
    "CONSOLE_BUILD_DIRECTORY_NAME",
    "CONSOLE_DIRECTORY_NAME",
    "REFERRER_POLICY",
    "X_CONTENT_TYPE_OPTIONS",
    "X_FRAME_OPTIONS",
    "add_console",
    "add_security_headers",
    "default_console_directory",
]

#: The front end's project inside the repository, and the directory its build writes to.
CONSOLE_DIRECTORY_NAME = "web"
CONSOLE_BUILD_DIRECTORY_NAME = "static"

#: The first path segment the build directory is never consulted for.
_RESERVED_FIRST_SEGMENT = "api"

#: Where a request may load anything from: this origin only. The console's scripts and
#: styles are its own build products, its data comes from the gateway's own ``/api``, and it
#: shows no content from any other site; ``img-src`` adds ``data:`` for images a chart may
#: inline. ``object-src 'none'`` bans plugin content, ``frame-ancestors 'none'`` and
#: ``X-Frame-Options: DENY`` forbid framing the console, ``base-uri 'self'`` and
#: ``form-action 'self'`` keep an injected page from redirecting its base or its forms.
#:
#: Styles may also be set by the console's own script, which ``'unsafe-inline'`` on ``style-src``
#: alone allows: React writes an element's size and position into its ``style`` attribute, and
#: the chart library lays a chart out at run time, so without it the console's diagram and
#: charts are drawn out of place. The grant is deliberately not made for scripts: no inline
#: script and no script from another site, which is what keeps content injected into a page
#: from running code. An attacker who could inject content could at worst restyle the page.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';"
    " img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none';"
    " frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)

#: Never guess a response's type from its content: the gateway declares every media type.
X_CONTENT_TYPE_OPTIONS = "nosniff"

#: The console is a full-page application, not a frame of another page.
X_FRAME_OPTIONS = "DENY"

#: Referrers stay inside this origin: the console's URLs are never sent to another site.
REFERRER_POLICY = "same-origin"

#: The headers :func:`add_security_headers` sets, in the order a response carries them.
_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
    ("X-Content-Type-Options", X_CONTENT_TYPE_OPTIONS),
    ("X-Frame-Options", X_FRAME_OPTIONS),
    ("Referrer-Policy", REFERRER_POLICY),
)


def default_console_directory() -> Path:
    """The directory the console's build products live in: ``<repository>/web/static``."""
    return (
        Path(__file__).resolve().parents[2] / CONSOLE_DIRECTORY_NAME / CONSOLE_BUILD_DIRECTORY_NAME
    )


def add_security_headers(app: FastAPI) -> None:
    """Put the four security headers on every response the application answers with.

    A response from any route — an API answer, an error envelope, a console page — carries
    them, because a browser applies them to whatever it received, not to what the route
    meant to send.
    """

    @app.middleware("http")
    async def security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        for header, value in _SECURITY_HEADERS:
            response.headers[header] = value
        return response


def add_console(app: FastAPI, directory: Path) -> None:
    """Serve the console's build ``directory`` at the root; serve nothing when it is absent.

    A gateway whose front end was never built answers ``GET /`` with the usual 404, exactly
    as it did before the console existed.
    """
    if not directory.is_dir():
        return
    root = directory.resolve()
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def console_page(path: str, request: Request) -> FileResponse:
        """One file of the console, or the index page its routing falls back to."""
        if path.split("/", 1)[0] == _RESERVED_FIRST_SEGMENT:
            raise _no_console_page(request)
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root):
            raise _no_console_page(request)
        if path == "" and index.is_file():  # the console's front door
            return _file(index)
        if candidate.is_dir():
            raise _no_console_page(request)
        if candidate.is_file():
            return _file(candidate)
        if _wants_html(request) and index.is_file():
            return _file(index)  # the console's own routing: this path is one of its pages
        raise _no_console_page(request)


def _file(path: Path) -> FileResponse:
    """One file of the build, at the media type its name names."""
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type)


def _wants_html(request: Request) -> bool:
    """Whether the request asked for an HTML page, the way a browser navigating does."""
    return "text/html" in request.headers.get("accept", "").lower()


def _no_console_page(request: Request) -> StarletteHTTPException:
    """The 404 every console-shaped refusal answers with: the same envelope as the API's."""
    return StarletteHTTPException(
        404, f"the {request.method} {request.url.path} path names no console page"
    )
