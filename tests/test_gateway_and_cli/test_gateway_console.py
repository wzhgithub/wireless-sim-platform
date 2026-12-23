"""The Web Console's pages: the gateway serves the front end's build directory at the root.

The console is a static React build the gateway serves when its directory exists: ``GET /``
answers the console's ``index.html``, an unknown path asked for as HTML falls back to the
index so the console's own routing works, a file that does not exist is a 404, and nothing
under ``/api/`` is ever answered from the build directory — the gateway's own routes live
there. The pages themselves require no session (they reveal nothing; the API behind them
requires an identified user already), and every response carries the security headers a
console that loads only its own scripts and talks only to its own origin runs with.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from wsim.gateway import ASGITransport, create_gateway_app
from wsim.gateway.service import GatewayService
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import make_service

#: The four headers every gateway response carries, and the values that suit a console
#: that loads only its own scripts and styles, makes requests only to its own origin, and
#: shows no content from other sites.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;"
        " font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none';"
        " base-uri 'self'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
}

INDEX_HTML = "<!doctype html><html><head><title>wsim console</title></head><body></body></html>"
APP_JS = "console.log('wsim console');\n"
API_FILE_TEXT = "I am a file named api inside the build directory"


@pytest.fixture
def console_dir(tmp_path: Path) -> Path:
    """A built front end: the index page, one script, and a file misleadingly named ``api``."""
    directory = tmp_path / "web"
    (directory / "assets").mkdir(parents=True)
    (directory / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (directory / "assets" / "app.js").write_text(APP_JS, encoding="utf-8")
    (directory / "api").write_text(API_FILE_TEXT, encoding="utf-8")
    return directory


@pytest.fixture
def app(service: GatewayService, console_dir: Path) -> FastAPI:
    """The gateway application serving the console built into ``console_dir``."""
    return create_gateway_app(service=service, console_dir=console_dir)


@pytest.fixture
def console(app: FastAPI) -> Iterator[httpx.Client]:
    """A plain HTTP client over the application: how a browser reaches the console's pages."""
    with httpx.Client(transport=ASGITransport(app), base_url="https://console.test") as client:
        yield client


def _looks_like_an_error_envelope(text: str) -> bool:
    return '"error_code"' in text


def test_the_root_answers_the_console_index_page(console: httpx.Client) -> None:
    response = console.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert INDEX_HTML in response.text


def test_a_console_route_answers_the_index_when_html_is_asked(console: httpx.Client) -> None:
    """The console routes its own paths: an unknown path asked for as HTML is the index."""
    response = console.get("/sessions/new", headers={"Accept": "text/html"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert INDEX_HTML in response.text


def test_an_html_ask_for_a_deep_link_is_still_the_console(console: httpx.Client) -> None:
    """Deep links work: the fallback does not depend on the path looking like a page."""
    response = console.get("/experiments/sweep-7/variants", headers={"Accept": "text/html"})

    assert response.status_code == 200
    assert INDEX_HTML in response.text


def test_a_file_of_the_console_is_served_with_its_media_type(console: httpx.Client) -> None:
    response = console.get("/assets/app.js")

    assert response.status_code == 200
    assert response.text == APP_JS
    assert "javascript" in response.headers["content-type"]


def test_a_missing_file_is_not_found(console: httpx.Client) -> None:
    """A path that names no file and asks for no HTML page is the usual 404 envelope."""
    response = console.get("/assets/no-such.js")

    assert response.status_code == 404
    assert _looks_like_an_error_envelope(response.text)


def test_nothing_under_api_is_served_from_the_build_directory(console: httpx.Client) -> None:
    """A file named ``api`` inside the build directory is never served: the API lives at /api."""
    response = console.get("/api")

    assert response.status_code == 404
    assert API_FILE_TEXT not in response.text
    assert _looks_like_an_error_envelope(response.text)


def test_an_unknown_api_route_is_never_the_console(console: httpx.Client) -> None:
    response = console.get("/api/v2/no-such")

    assert response.status_code == 404
    assert _looks_like_an_error_envelope(response.text)


def test_a_path_outside_the_build_directory_is_not_found(console: httpx.Client) -> None:
    response = console.get("/..%2fsecrets.txt")

    assert response.status_code == 404


def test_without_a_build_directory_the_root_is_not_found(tmp_path: Path) -> None:
    """A gateway whose console was never built serves no front end: ``GET /`` is a 404."""
    from wsim.store import SqliteArtifactStore

    with SqliteArtifactStore(tmp_path / "store") as store:
        app = create_gateway_app(service=make_service(store), console_dir=tmp_path / "never-built")
    with httpx.Client(transport=ASGITransport(app), base_url="https://console.test") as client:
        response = client.get("/")

    assert response.status_code == 404
    assert _looks_like_an_error_envelope(response.text)


def test_the_console_pages_require_no_session(console: httpx.Client) -> None:
    """The pages are static files that reveal nothing; the API behind them requires a user."""
    unauthenticated = console.get("/", headers={"Accept": "text/html"})

    assert unauthenticated.status_code == 200
    assert INDEX_HTML in unauthenticated.text


def test_the_security_headers_are_on_console_and_error_responses(
    console: httpx.Client,
) -> None:
    """A console page, a script and a 404 all carry the same four headers."""
    for path in ("/", "/assets/app.js", "/assets/no-such.js"):
        response = console.get(path)
        for header, value in SECURITY_HEADERS.items():
            assert response.headers[header] == value, f"{path} lacks {header}"


def test_the_security_headers_are_on_api_responses(
    app: FastAPI, store: SqliteArtifactStore, user: UserRecord
) -> None:
    """An authenticated API answer carries the headers too."""
    from .support import make_access_token

    raw = httpx.Client(transport=ASGITransport(app), base_url="https://console.test")
    answer = raw.get(
        "/api/v1/health", headers={"Authorization": f"Bearer {make_access_token(store, user)}"}
    )
    raw.close()

    assert answer.status_code == 200
    for header, value in SECURITY_HEADERS.items():
        assert answer.headers[header] == value, f"the health answer lacks {header}"
