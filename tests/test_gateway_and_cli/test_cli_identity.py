"""Seam S5 — the command line's identity: ``$WSIM_GATEWAY_TOKEN`` and the create-administrator
command.

A remote command presents the access token the environment names and is refused, in one readable
line and never a traceback, without it. ``create-administrator`` opens the first account of a
host, prints one token for it that works and the path of the gateway's certificate, and refuses
once any user exists.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from wsim.cli.main import app
from wsim.gateway import GATEWAY_CA_FILE_ENV, TOKEN_ENV, identity
from wsim.store import SqliteArtifactStore

from .support import live_gateway, make_access_token, make_user

#: The password the create-administrator command is driven with.
BOOTSTRAP_PASSWORD = "the-first-password"


# --------------------------------------------------------------------------
# The token the remote commands present
# --------------------------------------------------------------------------


def test_a_remote_command_without_a_token_fails_with_one_readable_line(
    runner: CliRunner,
    service: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with live_gateway(service) as live:
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(live.cert_path))
        monkeypatch.delenv(TOKEN_ENV, raising=False)

        result = runner.invoke(app, ["gateway", "capabilities", "--gateway-url", live.url])

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1 and lines[0].startswith("UNAUTHENTICATED")


def test_a_remote_command_succeeds_with_the_token_the_environment_names(
    runner: CliRunner,
    store: Any,
    service: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = make_access_token(store, make_user(store))
    with live_gateway(service) as live:
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(live.cert_path))
        monkeypatch.setenv(TOKEN_ENV, token)

        result = runner.invoke(
            app, ["gateway", "capabilities", "--gateway-url", live.url, "--json"]
        )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["engine_capability_api"] == "1.0.0"


# --------------------------------------------------------------------------
# The first administrator
# --------------------------------------------------------------------------


def bootstrap(
    runner: CliRunner, tmp_path: Path, *, username: str = "root", input_text: str | None = None
) -> Any:
    """Drive ``gateway create-administrator`` on a store the test owns, password typed twice."""
    return runner.invoke(
        app,
        ["gateway", "create-administrator", username, "--store-root", str(tmp_path / "authority")],
        input=input_text
        if input_text is not None
        else f"{BOOTSTRAP_PASSWORD}\n{BOOTSTRAP_PASSWORD}\n",
    )


def printed(result: Any, prefix: str) -> str:
    """The one line ``result`` printed under ``prefix``, without the prefix."""
    output: str = result.output
    line = next((text for text in output.splitlines() if text.startswith(prefix)), None)
    assert line is not None, output
    return line.removeprefix(prefix)


def test_create_administrator_prints_a_working_token_and_the_certificate_path(
    runner: CliRunner, tmp_path: Path
) -> None:
    root = tmp_path / "authority"

    result = bootstrap(runner, tmp_path)

    assert result.exit_code == 0, result.output
    token = printed(result, "access token: ")
    cert_path = Path(printed(result, "TLS certificate: "))
    assert cert_path.is_file() and cert_path.parent == root / "tls"
    with SqliteArtifactStore(root) as store:
        admin = store.get_user_by_username("root")
        assert admin is not None and admin.is_admin
        assert identity.authenticate(store, token=token) == admin


def test_create_administrator_refuses_once_any_user_exists(
    runner: CliRunner, tmp_path: Path
) -> None:
    first = bootstrap(runner, tmp_path, username="root")

    second = bootstrap(runner, tmp_path, username="root-2")

    assert first.exit_code == 0, first.output
    assert second.exit_code == 1
    assert "SEMANTIC_VALIDATION_ERROR" in second.output
    assert "already holds a user" in second.output


def test_create_administrator_refuses_mismatched_entries_and_a_short_password(
    runner: CliRunner, tmp_path: Path
) -> None:
    mismatched = bootstrap(runner, tmp_path, input_text="one-password\nanother\n")
    short = bootstrap(runner, tmp_path, input_text="short\nshort\n")

    assert mismatched.exit_code == 1 and "do not match" in mismatched.output
    assert short.exit_code == 1 and "SCHEMA_VALIDATION_ERROR" in short.output
