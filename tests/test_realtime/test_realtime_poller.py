"""Where a poller may fetch from, and what one fetch of a poller does."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import sqlite3
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from wsim.contracts import (
    RealtimePollerConfig,
    RealtimeSourceKind,
    RealtimeStreamConfig,
    ResourceNotFoundError,
    SchemaValidationError,
)
from wsim.realtime import (
    MAX_POLL_RESPONSE_BYTES,
    PollerOutcome,
    PollerTarget,
    RealtimeIngestService,
    RealtimePollerRunner,
    RealtimeStore,
    redact_values,
    validate_poller_url,
)
from wsim.realtime.poller import Resolver
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .conftest import STREAM_ID, event, ndjson

#: Long enough for a waiting step on a machine that is shared with other work.
PATIENCE = 30.0
#: Two public addresses, one of each family.
PUBLIC = "93.184.216.34"
PUBLIC_IPV6 = "2606:2800:220:1:248:1893:25c8:1946"
LOOPBACK = ("127.0.0.1", "::1")


def resolves(**hosts: str | tuple[str, ...]) -> Resolver:
    """A resolver that knows only ``hosts``, and can resolve nothing else."""
    table: dict[str, tuple[str, ...]] = {
        host: (addresses,) if isinstance(addresses, str) else addresses
        for host, addresses in hosts.items()
    }

    def resolve(host: str) -> tuple[str, ...]:
        try:
            return table[host]
        except KeyError:
            raise socket.gaierror(f"Name or service not known: {host}") from None

    return resolve


def account(authority: SqliteArtifactStore, username: str) -> UserRecord:
    made = authority.get_user_by_username(username)
    assert made is not None
    return made


def refused(url: str, **options: Any) -> SchemaValidationError:
    with pytest.raises(SchemaValidationError) as excinfo:
        validate_poller_url(url, **options)
    return excinfo.value


# ---------------------------------------------------------------------------
# addresses a poller must never fetch from
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "unsupported_scheme"),
        ("ftp://collector.example/events", "unsupported_scheme"),
        ("gopher://collector.example/1", "unsupported_scheme"),
        ("//collector.example/events", "unsupported_scheme"),
        ("collector.example/events", "unsupported_scheme"),
        ("http:///events", "missing_host"),
        ("http://", "missing_host"),
        ("http://127.0.0.1", "blocked_address"),
        ("http://127.0.0.1:8000/events", "blocked_address"),
        ("http://[::1]", "blocked_address"),
        ("http://0.0.0.0/events", "blocked_address"),
        ("http://169.254.169.254/latest/meta-data", "blocked_address"),
        ("http://[fe80::1]/events", "blocked_address"),
        ("http://10.0.0.1", "blocked_address"),
        ("http://172.16.5.4/events", "blocked_address"),
        ("http://172.31.255.254/events", "blocked_address"),
        ("http://192.168.1.1", "blocked_address"),
        ("http://100.100.100.200/latest/meta-data", "blocked_address"),
        ("http://[::ffff:127.0.0.1]/events", "blocked_address"),
        ("http://[::ffff:169.254.169.254]/latest/meta-data", "blocked_address"),
        ("http://[64:ff9b::7f00:1]/events", "blocked_address"),
        ("http://[fc00::1]/events", "blocked_address"),
        ("http://[fd12:3456:789a::1]/events", "blocked_address"),
        ("http://[::]/events", "blocked_address"),
        ("http://224.0.0.1/events", "blocked_address"),
        ("http://[ff02::1]/events", "blocked_address"),
        ("http://240.0.0.1/events", "blocked_address"),
        ("http://[2002:7f00:1::]/events", "blocked_address"),
    ],
    ids=[
        "a_file",
        "ftp",
        "gopher",
        "no_scheme",
        "a_bare_path",
        "no_host",
        "nothing_after_the_scheme",
        "ipv4_loopback",
        "ipv4_loopback_with_a_port",
        "ipv6_loopback",
        "the_unspecified_address",
        "the_cloud_metadata_address",
        "an_ipv6_link_local_address",
        "a_private_10_address",
        "a_private_172_address",
        "the_top_of_the_private_172_range",
        "a_private_192_address",
        "shared_address_space",
        "ipv4_loopback_written_inside_ipv6",
        "the_metadata_address_written_inside_ipv6",
        "ipv4_loopback_through_nat64",
        "a_unique_local_address",
        "another_unique_local_address",
        "the_unspecified_ipv6_address",
        "an_ipv4_multicast_address",
        "an_ipv6_multicast_address",
        "a_reserved_ipv4_address",
        "a_6to4_address_of_loopback",
    ],
)
def test_an_address_a_poller_must_not_fetch_from_is_refused(url: str, reason: str) -> None:
    error = refused(url)

    assert (error.http_status, error.details["reason"]) == (400, reason)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:pass@example.com",
        "http://user@example.com",
        "http://:@example.com",
        "https://example.com:secret@collector.example/events",
        "http://example.com@127.0.0.1/events",
    ],
    ids=[
        "a_user_and_a_password",
        "a_user_alone",
        "an_empty_user_and_password",
        "a_user_and_a_password_before_the_real_host",
        "a_host_written_to_look_like_the_user",
    ],
)
def test_an_address_that_carries_credentials_is_refused(url: str) -> None:
    assert refused(url).details["reason"] == "credentials_in_url"


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://example.com:abc/events", "invalid_port"),
        ("http://example.com:70000/events", "invalid_port"),
        ("http://example.com:-1/events", "invalid_port"),
        ("http://exa mple.com/events", "invalid_url"),
        ("http://example.com/ev\r\nents", "invalid_url"),
        ("http://example.com/\tevents", "invalid_url"),
        ("http://exam ple.com:8000", "invalid_url"),
    ],
    ids=[
        "a_port_that_is_not_a_number",
        "a_port_past_65535",
        "a_negative_port",
        "a_space_in_the_host",
        "a_line_break_in_the_path",
        "a_tab_in_the_path",
        "a_space_in_the_host_before_a_port",
    ],
)
def test_an_address_that_is_malformed_is_refused(url: str, reason: str) -> None:
    assert refused(url).details["reason"] == reason


@pytest.mark.parametrize(
    ("host", "addresses"),
    [
        ("localhost", LOOPBACK),
        ("collector.internal", ("10.1.2.3",)),
        ("metadata.service", ("169.254.169.254",)),
        ("collector.example", ("93.184.216.34", "192.168.0.9")),
    ],
    ids=["localhost", "a_private_answer", "a_metadata_answer", "a_mixed_answer"],
)
def test_a_host_that_resolves_to_a_forbidden_address_is_refused(
    host: str, addresses: tuple[str, ...]
) -> None:
    error = refused(f"http://{host}/events", resolver=resolves(**{host: addresses}))

    assert error.details["reason"] == "blocked_address"
    assert error.details["address"] == sorted(addresses)[0]


def test_localhost_is_refused_by_the_platforms_own_resolver() -> None:
    error = refused("http://localhost/events")

    assert (error.http_status, error.details["reason"]) == (400, "blocked_address")
    assert error.details["address_kind"] == "loopback"


@pytest.mark.parametrize(
    "host",
    ["2130706433", "127.1", "0x7f.1", "0x7f000001", "127.0.0.1.", "LOOPBACK"],
    ids=[
        "a_decimal_number",
        "two_of_the_four_parts",
        "hexadecimal",
        "hexadecimal_in_full",
        "a_trailing_dot",
        "capitals",
    ],
)
def test_a_host_is_checked_at_the_address_it_resolves_to(host: str) -> None:
    """A host is looked up however it is written, and what it resolves to is what is checked: an
    older spelling of a loopback address is refused once it resolves to one."""
    resolver = resolves(**{host.lower(): "127.0.0.1"})  # the guard reads a host in lower case

    error = refused(f"http://{host}/events", resolver=resolver)

    assert error.details["reason"] == "blocked_address"
    assert error.details["address"] == "127.0.0.1"


def test_a_host_that_cannot_be_resolved_is_refused() -> None:
    error = refused("http://no-such-host.invalid/events")

    assert error.details["reason"] == "unresolvable_host"
    assert error.details["host"] == "no-such-host.invalid"


def test_a_resolver_that_answers_with_nothing_or_with_no_address_is_refused() -> None:
    def nothing(host: str) -> tuple[str, ...]:
        return ()

    with pytest.raises(SchemaValidationError) as excinfo:
        validate_poller_url("http://collector.example/events", resolver=nothing)
    assert excinfo.value.details["reason"] == "unresolvable_host"

    def nonsense(host: str) -> tuple[str, ...]:
        return ("not an address",)

    with pytest.raises(SchemaValidationError) as excinfo:
        validate_poller_url("http://collector.example/events", resolver=nonsense)
    assert excinfo.value.details["reason"] == "invalid_address"


def test_a_refusal_names_the_address_and_why() -> None:
    error = refused("http://169.254.169.254/latest/meta-data")

    assert error.details == {
        "reason": "blocked_address",
        "host": "169.254.169.254",
        "address": "169.254.169.254",
        "address_kind": "link_local",
    }
    assert refused("http://10.0.0.1").details["address_kind"] == "private"
    assert refused("http://127.0.0.1").details["address_kind"] == "loopback"
    assert refused("http://0.0.0.0").details["address_kind"] == "unspecified"
    assert refused("http://224.0.0.1").details["address_kind"] == "multicast"


def test_a_refusal_never_repeats_the_credentials_an_address_carried() -> None:
    user, secret = "collector-agent", "Zx9-credential-77"
    url = f"http://{user}:{secret}@example.com"

    error = refused(url)

    said = error.message + repr(error.details) + repr(error.to_dict())
    assert secret not in said
    assert f"{user}:" not in said
    assert error.details["reason"] == "credentials_in_url"


# ---------------------------------------------------------------------------
# addresses a poller may fetch from
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "scheme", "host", "port", "addresses"),
    [
        ("http://93.184.216.34/events", "http", "93.184.216.34", None, (PUBLIC,)),
        ("https://93.184.216.34:8443/events?since=7", "https", "93.184.216.34", 8443, (PUBLIC,)),
        ("HTTP://93.184.216.34/events", "http", "93.184.216.34", None, (PUBLIC,)),
        (f"http://[{PUBLIC_IPV6}]/events", "http", PUBLIC_IPV6, None, (PUBLIC_IPV6,)),
        (f"https://[{PUBLIC_IPV6}]:443/events", "https", PUBLIC_IPV6, 443, (PUBLIC_IPV6,)),
    ],
    ids=["ipv4", "ipv4_with_a_port", "a_scheme_in_capitals", "ipv6", "ipv6_with_a_port"],
)
def test_a_public_address_is_allowed(
    url: str, scheme: str, host: str, port: int | None, addresses: tuple[str, ...]
) -> None:
    target = validate_poller_url(url)

    assert target == PollerTarget(url=url, scheme=scheme, host=host, port=port, addresses=addresses)


def test_a_public_host_is_resolved_and_allowed() -> None:
    target = validate_poller_url(
        "https://collector.example/events?since=7",
        resolver=resolves(**{"collector.example": PUBLIC}),
    )

    assert (target.scheme, target.host, target.port) == ("https", "collector.example", None)
    assert target.addresses == (PUBLIC,)


def test_a_host_with_several_public_addresses_lists_them_all_once() -> None:
    target = validate_poller_url(
        "http://collector.example/events",
        resolver=resolves(**{"collector.example": (PUBLIC_IPV6, PUBLIC, PUBLIC)}),
    )

    assert target.addresses == tuple(sorted({PUBLIC, PUBLIC_IPV6}))


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:8000/events", "http://[::1]:8000/events", "http://localhost:8000/events"],
)
def test_a_loopback_address_is_allowed_only_when_the_guard_is_told_to_allow_it(url: str) -> None:
    resolver = resolves(localhost=LOOPBACK)

    with pytest.raises(SchemaValidationError):
        validate_poller_url(url, resolver=resolver)
    allowed = validate_poller_url(url, allow_loopback=True, resolver=resolver)

    assert allowed.addresses
    assert set(allowed.addresses) <= set(LOOPBACK)


def test_allowing_loopback_still_refuses_every_other_forbidden_address() -> None:
    for url in (
        "http://10.0.0.1",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.1.1",
        "http://100.100.100.200",
        "http://[fd00::1]",
    ):
        assert refused(url, allow_loopback=True).details["reason"] == "blocked_address"


def test_a_guard_that_allows_loopback_still_refuses_an_address_with_credentials() -> None:
    assert refused("http://u:p@127.0.0.1", allow_loopback=True).details["reason"] == (
        "credentials_in_url"
    )


# ---------------------------------------------------------------------------
# one fetch of a poller
# ---------------------------------------------------------------------------

#: What a poller's authorization header holds. It must never be said outside the poller.
SECRET = "Bearer s3cr3t-token-9f2a"
TOKEN = "tok-7"
HEADERS = {"Authorization": SECRET, "X-Site-Token": TOKEN}
ADDRESS = {"collector.example": PUBLIC}

Handler = Callable[[httpx.Request], httpx.Response]


def poller(**changes: Any) -> RealtimePollerConfig:
    fields: dict[str, Any] = {
        "poller_id": "lab-poller",
        "stream_id": STREAM_ID,
        "url": "https://collector.example/events?since=7",
        "poll_interval_ms": 250.0,
        "timeout_ms": 1_500,
        "headers": dict(HEADERS),
    }
    return RealtimePollerConfig(**{**fields, **changes})


@pytest.fixture
def root(authority: SqliteArtifactStore) -> UserRecord:
    """An Administrator: only one may set up a poller."""
    authority.create_user("root", "x" * 64, is_admin=True)
    return account(authority, "root")


@pytest.fixture
def lab(realtime_store: RealtimeStore, root: UserRecord) -> RealtimePollerConfig:
    """A configured stream, and a poller for it that an Administrator set up."""
    realtime_store.save_stream(RealtimeStreamConfig(stream_id=STREAM_ID))
    realtime_store.save_poller(poller(), viewer=root)
    return poller()


def runner_for(
    service: RealtimeIngestService,
    handler: Handler,
    *,
    resolver: Resolver | None = None,
    **options: Any,
) -> tuple[RealtimePollerRunner, httpx.AsyncClient]:
    """A runner whose fetches answer as ``handler`` says, over a client the test keeps."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    runner = RealtimePollerRunner(
        service,
        client=client,
        resolver=resolver if resolver is not None else resolves(**ADDRESS),
        **options,
    )
    return runner, client


async def test_one_fetch_takes_the_events_a_collector_answers_with_into_their_stream(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=ndjson([event(1), event(2)]))

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert outcome == PollerOutcome(
        poller_id="lab-poller",
        stream_id=STREAM_ID,
        status="polled",
        http_status=200,
        result=outcome.result,
    )
    assert outcome.result is not None
    assert (outcome.result.received, outcome.result.live, outcome.result.rejected) == (2, 2, 0)
    assert service.snapshot(STREAM_ID).received == 2
    assert runner.last_outcome("lab-poller") == outcome
    # The fetch went to the address that was checked, and named the host the poller was given.
    [request] = seen
    # The poller's address named no port, so the fetch names none either.
    assert (request.method, request.url.host, request.url.port) == ("GET", PUBLIC, None)
    assert (request.url.path, request.url.query.decode()) == ("/events", "since=7")
    assert request.headers["host"] == "collector.example"
    assert request.extensions["sni_hostname"] == "collector.example"
    assert request.headers["authorization"] == SECRET
    assert request.headers["x-site-token"] == TOKEN
    # The poller's timeout bounds every phase of the fetch, connecting and reading alike.
    assert request.extensions["timeout"] == {"connect": 1.5, "read": 1.5, "write": 1.5, "pool": 1.5}


@pytest.mark.parametrize(
    "body",
    [
        ndjson([event(1), event(2)]),
        b'{"schema_version": "1.0", "events": ['
        + ndjson([event(1)])
        + b","
        + ndjson([event(2)])
        + b"]}",
        b"[" + ndjson([event(1)]) + b"," + ndjson([event(2)]) + b"]",
    ],
    ids=["ndjson", "a_json_batch", "a_json_array"],
)
async def test_a_collector_may_answer_in_any_shape_a_push_may_have(
    service: RealtimeIngestService, lab: RealtimePollerConfig, body: bytes
) -> None:
    runner, client = runner_for(service, lambda request: httpx.Response(200, content=body))
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert outcome.status == "polled"
    assert outcome.result is not None and outcome.result.live == 2


async def test_events_a_poller_fetches_are_taken_in_as_coming_from_where_their_stream_says(
    realtime_store: RealtimeStore, service: RealtimeIngestService, root: UserRecord
) -> None:
    realtime_store.save_stream(
        RealtimeStreamConfig(stream_id="replayed", source_kind=RealtimeSourceKind.REPLAY)
    )
    realtime_store.save_poller(poller(stream_id="replayed"), viewer=root)
    runner, client = runner_for(
        service, lambda request: httpx.Response(200, content=ndjson([event(1)]))
    )
    try:
        await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    [record] = service.recent_events("replayed")
    assert record.source_kind is RealtimeSourceKind.REPLAY


async def test_a_collector_that_answers_nothing_is_polled_and_takes_nothing_in(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    runner, client = runner_for(service, lambda request: httpx.Response(204))
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert outcome.status == "polled"
    assert outcome.http_status == 204
    assert outcome.result is not None and outcome.result.received == 0
    assert service.snapshot(STREAM_ID).received == 0


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_a_redirect_is_not_followed(
    service: RealtimeIngestService, lab: RealtimePollerConfig, status: int
) -> None:
    """A redirect to an address nobody checked would carry the poller, and its headers, around
    the guard; so the poller stops at the redirect."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.host}{request.url.path}")
        return httpx.Response(
            status, headers={"location": "http://169.254.169.254/latest/meta-data"}
        )

    runner, client = runner_for(service, handle)
    # ...even when the client it fetches with would follow a redirect if it were asked to.
    client.follow_redirects = True
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert seen == [f"{PUBLIC}/events"]
    assert (outcome.status, outcome.http_status, outcome.reason) == (
        "failed",
        status,
        "http_status",
    )
    assert service.snapshot(STREAM_ID).received == 0


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
async def test_an_answer_that_is_not_a_success_takes_nothing_in(
    service: RealtimeIngestService, lab: RealtimePollerConfig, status: int
) -> None:
    runner, client = runner_for(
        service, lambda request: httpx.Response(status, content=ndjson([event(1)]))
    )
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.http_status, outcome.reason, outcome.result) == (
        "failed",
        status,
        "http_status",
        None,
    )
    assert service.snapshot(STREAM_ID).received == 0


async def test_a_fetch_that_times_out_fails_and_takes_nothing_in(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("the collector did not answer in time")

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason, outcome.http_status) == ("failed", "timeout", None)
    assert "did not answer" in outcome.error
    assert service.snapshot(STREAM_ID).received == 0


async def test_a_fetch_that_cannot_be_made_fails_and_the_next_fetch_is_tried(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    answering = [False]

    def handle(request: httpx.Request) -> httpx.Response:
        if not answering[0]:
            raise httpx.ConnectError("[Errno 61] Connection refused")
        return httpx.Response(200, content=ndjson([event(1)]))

    runner, client = runner_for(service, handle)
    try:
        failed = await runner.poll_once("lab-poller")
        answering[0] = True
        polled = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (failed.status, failed.reason) == ("failed", "fetch_failed")
    assert "[Errno 61] Connection refused" in failed.error
    assert polled.status == "polled"
    assert runner.last_outcome("lab-poller") == polled


async def test_an_answer_past_the_response_limit_is_dropped_as_soon_as_it_grows_past_it(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    chunk = b"x" * (1 << 20)
    pulled = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal pulled
        for _ in range(40):  # 40 MiB on offer, of which no more than 9 MiB may be read
            pulled += 1
            yield chunk

    runner, client = runner_for(service, lambda request: httpx.Response(200, content=body()))
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason) == ("failed", "response_too_large")
    assert pulled == 9
    assert service.snapshot(STREAM_ID).received == 0


async def test_an_answer_whose_declared_length_is_past_the_response_limit_is_not_read(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    runner, client = runner_for(
        service,
        lambda request: httpx.Response(
            200, headers={"content-length": str(MAX_POLL_RESPONSE_BYTES + 1)}
        ),
    )
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason) == ("failed", "response_too_large")


async def test_an_answer_at_the_response_limit_is_taken_in(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    document = ndjson([event(1)])
    padding = b" " * (MAX_POLL_RESPONSE_BYTES - len(document) - 1) + b"\n"
    runner, client = runner_for(
        service, lambda request: httpx.Response(200, content=document + padding)
    )
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert outcome.status == "polled"
    assert len(document + padding) == MAX_POLL_RESPONSE_BYTES


async def test_an_answer_that_cannot_be_taken_in_fails_and_the_poller_is_polled_again(
    service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    bodies = [b"\xff\xfe not text", ndjson([event(1)])]

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=bodies.pop(0))

    runner, client = runner_for(service, handle)
    try:
        failed = await runner.poll_once("lab-poller")
        polled = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (failed.status, failed.reason, failed.error_code) == (
        "failed",
        "not_utf8_text",
        "SCHEMA_VALIDATION_ERROR",
    )
    assert polled.status == "polled"


async def test_the_address_is_checked_again_at_every_fetch(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    root: UserRecord,
    lab: RealtimePollerConfig,
) -> None:
    """A host may answer with one address when the poller is stored and with another later. The
    fetch goes to an address that was checked for that fetch."""
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=ndjson([event(1)]))

    # The host now says it is somewhere private.
    moved = resolves(**{"collector.example": "10.0.0.7"})
    runner, client = runner_for(service, handle, resolver=moved)
    try:
        refused = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (refused.status, refused.reason) == ("failed", "blocked_address")
    assert "10.0.0.7" in refused.error
    assert seen == []
    assert service.snapshot(STREAM_ID).received == 0


async def test_a_disabled_poller_is_not_fetched(
    realtime_store: RealtimeStore,
    root: UserRecord,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
) -> None:
    realtime_store.save_poller(poller(enabled=False), viewer=root)
    runner, client = runner_for(service, lambda request: httpx.Response(204))
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason, outcome.http_status) == (
        "skipped",
        "poller_disabled",
        None,
    )
    assert service.snapshot(STREAM_ID).received == 0


async def test_a_poller_whose_stream_is_disabled_is_not_fetched(
    realtime_store: RealtimeStore, service: RealtimeIngestService, lab: RealtimePollerConfig
) -> None:
    realtime_store.save_stream(RealtimeStreamConfig(stream_id=STREAM_ID, enabled=False))

    runner, client = runner_for(service, lambda request: httpx.Response(204))
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason) == ("skipped", "stream_disabled")


async def test_an_unknown_poller_is_not_polled(service: RealtimeIngestService) -> None:
    runner = RealtimePollerRunner(service)
    try:
        with pytest.raises(ResourceNotFoundError) as excinfo:
            await runner.poll_once("nowhere")
    finally:
        await runner.aclose()

    assert excinfo.value.details == {"poller_id": "nowhere"}
    assert runner.last_outcome("nowhere") is None


# ---------------------------------------------------------------------------
# what is never said about a poller's headers
# ---------------------------------------------------------------------------


async def test_header_values_reach_no_outcome_and_no_log_even_when_a_fetch_fails_tellingly(
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    answers = iter(
        [
            httpx.Response(500),
            httpx.Response(200, content=b"\xff\xfe"),
            httpx.Response(200, headers={"content-length": str(MAX_POLL_RESPONSE_BYTES + 1)}),
        ]
    )

    def handle(request: httpx.Request) -> httpx.Response:
        if polls[0] < 2:
            # A transport that fails with everything it was about to send in its message.
            raise httpx.ConnectError(
                f"refused while sending Authorization: {request.headers['authorization']}"
                f" and X-Site-Token: {request.headers['x-site-token']}"
            )
        return next(answers)

    polls = [0]

    def counting(request: httpx.Request) -> httpx.Response:
        polls[0] += 1
        return handle(request)

    runner, client = runner_for(service, counting)
    try:
        outcomes = [await runner.poll_once("lab-poller") for _ in range(5)]
    finally:
        await client.aclose()

    assert [outcome.status for outcome in outcomes] == ["failed"] * 5
    said = "".join(outcome.model_dump_json() for outcome in outcomes) + caplog.text
    said += "".join(repr(outcome) for outcome in outcomes)
    assert SECRET not in said
    assert TOKEN not in said
    # The reason is still there to read, with the values taken out of it.
    assert "refused while sending Authorization: [redacted]" in outcomes[0].error


# ---------------------------------------------------------------------------
# the background loop
# ---------------------------------------------------------------------------


class StopLoop(Exception):
    """Raised by a test's stand-in for sleeping, to end the loop at a known moment."""


async def test_the_loop_polls_each_enabled_poller_on_its_own_period(
    realtime_store: RealtimeStore,
    root: UserRecord,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
) -> None:
    realtime_store.save_poller(
        poller(poller_id="slow-poller", poll_interval_ms=1_000.0), viewer=root
    )
    realtime_store.save_poller(poller(poller_id="off-poller", enabled=False), viewer=root)
    polls: dict[str, int] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        # Which poller is fetching is told by its period, which the request carries as its timeout.
        polls[request.url.path] = polls.get(request.url.path, 0) + 1
        return httpx.Response(200, content=ndjson([event(1)]))

    clock = [0.0]
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) == 5:
            raise StopLoop
        clock[0] += delay  # only sleeping moves this clock, so the schedule is exact
        await asyncio.sleep(0)

    runner, client = runner_for(service, handle, monotonic=lambda: clock[0], sleep=sleep)
    try:
        with pytest.raises(StopLoop):
            await asyncio.wait_for(runner.run_forever(), PATIENCE)
    finally:
        await client.aclose()

    # At 0 s both pollers fetch; the fast one again at 0.25, 0.5, 0.75 s; both again at 1 s.
    assert sleeps == [0.25, 0.25, 0.25, 0.25, 0.25]
    assert sum(polls.values()) == 7
    assert service.counters(STREAM_ID).received == 7
    assert realtime_store.poller_ids() == ("lab-poller", "slow-poller")


async def test_a_poller_that_keeps_failing_does_not_stop_the_loop_or_the_other_pollers(
    realtime_store: RealtimeStore,
    root: UserRecord,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
) -> None:
    realtime_store.save_poller(
        poller(
            poller_id="other-poller", url="https://collector.example/other", poll_interval_ms=500.0
        ),
        viewer=root,
    )
    polls: dict[str, int] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        polls[request.url.path] = polls.get(request.url.path, 0) + 1
        if request.url.path == "/events":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, content=ndjson([event(1)]))

    clock = [0.0]
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) == 3:
            raise StopLoop
        clock[0] += delay
        await asyncio.sleep(0)

    runner, client = runner_for(service, handle, monotonic=lambda: clock[0], sleep=sleep)
    try:
        with pytest.raises(StopLoop):
            await asyncio.wait_for(runner.run_forever(), PATIENCE)
    finally:
        await client.aclose()

    assert polls == {"/events": 3, "/other": 2}
    failing = runner.last_outcome("lab-poller")
    working = runner.last_outcome("other-poller")
    assert failing is not None and failing.status == "failed"
    assert working is not None and working.status == "polled"
    assert service.snapshot(STREAM_ID).received == 2


async def test_a_poller_stored_while_the_loop_runs_is_polled(
    realtime_store: RealtimeStore,
    root: UserRecord,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
) -> None:
    polls: dict[str, int] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        polls[request.url.path] = polls.get(request.url.path, 0) + 1
        return httpx.Response(200, content=ndjson([event(1)]))

    clock = [0.0]
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) == 3:
            raise StopLoop
        if len(sleeps) == 1:
            realtime_store.save_poller(
                poller(poller_id="late-poller", url="https://collector.example/late"), viewer=root
            )
        clock[0] += delay
        await asyncio.sleep(0)

    runner, client = runner_for(service, handle, monotonic=lambda: clock[0], sleep=sleep)
    try:
        with pytest.raises(StopLoop):
            await asyncio.wait_for(runner.run_forever(), PATIENCE)
    finally:
        await client.aclose()

    assert polls == {"/events": 3, "/late": 2}


async def test_a_poller_removed_between_being_listed_and_being_fetched_does_not_end_the_loop(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop lists the pollers to run and then fetches each. A poller removed in between is
    found gone when it is fetched; the loop must go on to the others."""
    # Listed as a poller to run, but stored nowhere: as one removed in that moment would be.
    monkeypatch.setattr(
        realtime_store, "poller_ids", lambda *, enabled_only=True: ("ghost-poller", "lab-poller")
    )
    polls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        polls.append(request.url.path)
        return httpx.Response(200, content=ndjson([event(1)]))

    clock = [0.0]

    async def sleep(delay: float) -> None:
        # Each turn of the loop takes a moment of its own, as it does with a real clock.
        clock[0] += max(delay, 0.05)
        if len(polls) >= 3:
            raise StopLoop
        await asyncio.sleep(0)

    runner, client = runner_for(service, handle, monotonic=lambda: clock[0], sleep=sleep)
    try:
        with pytest.raises(StopLoop):
            await asyncio.wait_for(runner.run_forever(), PATIENCE)
    finally:
        await client.aclose()

    assert polls == ["/events", "/events", "/events"]
    assert service.snapshot(STREAM_ID).received == 3


async def test_the_loop_ends_when_its_task_is_cancelled(service: RealtimeIngestService) -> None:
    async def never(delay: float) -> None:
        await asyncio.Event().wait()

    runner = RealtimePollerRunner(service, sleep=never)
    task = asyncio.create_task(runner.run_forever())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert task.done() is False

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_loop_with_no_pollers_waits_and_is_still_cancelled(
    service: RealtimeIngestService,
) -> None:
    waited: list[float] = []

    async def sleep(delay: float) -> None:
        waited.append(delay)
        if len(waited) == 3:
            task.cancel()
        await asyncio.sleep(0)

    runner = RealtimePollerRunner(service, sleep=sleep)
    task = asyncio.create_task(runner.run_forever())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, PATIENCE)

    assert waited == [1.0, 1.0, 1.0]


# ---------------------------------------------------------------------------
# the client the runner uses
# ---------------------------------------------------------------------------


async def test_the_runner_leaves_a_client_it_was_given_open_and_closes_one_it_made(
    service: RealtimeIngestService,
) -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(204)))
    given = RealtimePollerRunner(service, client=client)
    await given.aclose()
    assert client.is_closed is False
    await client.aclose()

    made = RealtimePollerRunner(service)
    await made.aclose()

    assert made.closed


async def test_the_runner_makes_a_client_that_follows_no_redirect_and_no_proxy_setting(
    service: RealtimeIngestService,
) -> None:
    runner = RealtimePollerRunner(service)
    try:
        # A redirect would carry the poller around the address guard, and a proxy set in the
        # gateway's environment would have it fetch through a host nobody checked.
        assert runner.client.follow_redirects is False
        assert runner.client.trust_env is False
    finally:
        await runner.aclose()


async def test_the_runner_may_be_used_as_an_async_context(service: RealtimeIngestService) -> None:
    async with RealtimePollerRunner(service) as runner:
        assert isinstance(runner, RealtimePollerRunner)
        assert not runner.closed

    assert runner.closed


# ---------------------------------------------------------------------------
# what a poller's headers may be, and what is said about them
# ---------------------------------------------------------------------------


def stored_without_a_check(authority: SqliteArtifactStore, headers: dict[str, str]) -> None:
    """Write a poller's headers straight into its row, as a row written before the store checked
    headers, or by another hand, would read."""
    with sqlite3.connect(authority.db_path) as conn:
        conn.execute(
            "UPDATE realtime_pollers SET headers_json=? WHERE poller_id='lab-poller'",
            (json.dumps(headers),),
        )


async def test_a_stored_header_value_with_a_line_break_is_refused_before_the_fetch_and_never_said(
    authority: SqliteArtifactStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    stored_without_a_check(
        authority, {"Authorization": "s3cr3t\r\nInjected: 1", "X-Token": "tok-9"}
    )
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(204)

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert sent == []
    assert (outcome.status, outcome.reason, outcome.error_code) == (
        "failed",
        "illegal_header",
        "SCHEMA_VALIDATION_ERROR",
    )
    said = outcome.model_dump_json() + caplog.text + repr(runner.last_outcome("lab-poller"))
    assert "s3cr3t" not in said
    assert "Injected" not in said
    assert "Authorization" in outcome.error  # the refusal still says which header is wrong


@pytest.mark.parametrize("value", ["s3cr3t\nInjected: 1", "Bearer tok\n", "t\x00", "t\x7f"])
async def test_every_stored_header_value_with_a_control_character_is_refused_before_any_fetch(
    authority: SqliteArtifactStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    value: str,
) -> None:
    stored_without_a_check(authority, {"X-Site-Token": value})
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(204)

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert sent == []
    assert (outcome.status, outcome.reason) == ("failed", "illegal_header")
    assert "X-Site-Token" in outcome.error


def test_a_value_is_taken_out_of_every_spelling_a_library_could_write_it_in() -> None:
    value = "s3cr3t\r\nInjected: 1"
    written = [
        value,  # as it is
        repr(value),  # as Python writes text
        ascii(value),  # as Python writes text without its letters
        repr(value.encode("latin-1", "replace")),  # as a wire library writes bytes
    ]

    for text in written:
        said = redact_values(f"Illegal header value {text}", (value,))

        assert "s3cr3t" not in said
        assert "Injected" not in said


async def test_a_header_value_repeated_by_a_failing_fetch_in_any_spelling_is_never_said(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    root: UserRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    # A value whose spellings differ from itself: Python writes its backslash and its quote
    # differently, and a library strips the whitespace from the ends of a header.
    angled = 'Bearer "tok"\\7'
    realtime_store.save_poller(
        poller(headers={"Authorization": angled, "X-Site-Token": "  tok-7  "}), viewer=root
    )

    def handle(request: httpx.Request) -> httpx.Response:
        # A transport that fails with everything it was about to send, in every spelling.
        value = request.headers["authorization"]
        token = request.headers["x-site-token"]
        raise httpx.ConnectError(
            f"refused {value} {value!r} {ascii(value)} {value.encode()!r} {token!r}"
            f" {token.encode()!r}"
        )

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason) == ("failed", "fetch_failed")
    said = outcome.model_dump_json() + caplog.text + repr(runner.last_outcome("lab-poller"))
    assert "tok" not in said
    assert "[redacted]" in outcome.error  # the rest of the reason can still be read
    assert outcome.error.startswith("refused [redacted]")


async def test_a_header_value_with_letters_outside_ascii_fails_the_fetch_and_is_never_said(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    root: UserRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The HTTP client cannot send a header with a letter outside ASCII. Its refusal names one
    character and its place; the value itself must not be said anywhere."""
    caplog.set_level("DEBUG")
    realtime_store.save_poller(poller(headers={"Authorization": "Bearer töké-ключ"}), viewer=root)
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(204)

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert sent == []
    assert outcome.status == "failed"
    said = outcome.model_dump_json() + caplog.text + repr(runner.last_outcome("lab-poller"))
    assert "Bearer" not in said
    assert "töké" not in said
    assert "ключ" not in said


async def test_a_refusal_of_the_request_headers_by_the_wire_layer_does_not_repeat_the_headers(
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The wire layer refuses an illegal header with its value in the message. That message is
    not repeated, whatever a header holds."""
    caplog.set_level("DEBUG")

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(
            f"Illegal header value {request.headers['authorization'].encode()!r}"
        )

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason, outcome.error_code) == (
        "failed",
        "illegal_header",
        "SCHEMA_VALIDATION_ERROR",
    )
    said = outcome.model_dump_json() + caplog.text
    assert SECRET not in said
    assert TOKEN not in said


async def test_a_host_header_given_to_a_poller_never_reaches_its_request(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    root: UserRecord,
) -> None:
    """Which host a fetch names follows from the address that was checked. A header given to the
    poller must not add a second name, in any spelling of the header."""
    realtime_store.save_poller(
        poller(
            headers={
                "host": "evil.internal",
                "HOST": "evil2.internal",
                "Host": "evil3.internal",
                "Authorization": SECRET,
            }
        ),
        viewer=root,
    )
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, content=ndjson([event(1)]))

    runner, client = runner_for(service, handle)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert outcome.status == "polled"
    [request] = sent
    assert request.headers.get_list("host") == ["collector.example"]
    assert request.url.host == PUBLIC
    # The other headers the poller was given are sent as they were given.
    assert request.headers["authorization"] == SECRET


# ---------------------------------------------------------------------------
# what a collector answers, and what is said about it
# ---------------------------------------------------------------------------


def stream_named_by_the_authorization_header(request: httpx.Request) -> httpx.Response:
    """Answer as a collector that repeats the Authorization header it was sent, written where
    the name of the stream should be."""
    return httpx.Response(200, json={"stream_id": request.headers["authorization"], "events": []})


def nothing_of_the_header_is_said_in(
    runner: RealtimePollerRunner, outcome: PollerOutcome, caplog: pytest.LogCaptureFixture
) -> None:
    said = (
        outcome.error
        + outcome.model_dump_json()
        + repr(runner.last_outcome("lab-poller"))
        + caplog.text
    )
    assert SECRET not in said
    assert "Bearer" not in said
    assert "[redacted]" in outcome.error


async def test_a_collector_answering_with_a_header_as_the_stream_name_does_not_repeat_it(
    service: RealtimeIngestService, lab: RealtimePollerConfig, caplog: pytest.LogCaptureFixture
) -> None:
    """The refusal of a batch that names another stream repeats that name. When a collector
    writes a header's value there, the refusal would repeat the value, and so would the outcome,
    the last outcome and the log, unless every message is scrubbed where the outcome is made."""
    caplog.set_level("DEBUG")
    runner, client = runner_for(service, stream_named_by_the_authorization_header)
    try:
        outcome = await runner.poll_once("lab-poller")
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason, outcome.error_code) == (
        "failed",
        "another_stream",
        "SCHEMA_VALIDATION_ERROR",
    )
    nothing_of_the_header_is_said_in(runner, outcome, caplog)


class EchoingCollector(BaseHTTPRequestHandler):
    """A collector on this machine that answers with the Authorization header it was sent,
    written where the name of the stream should be."""

    def do_GET(self) -> None:
        body = json.dumps(
            {"stream_id": self.headers.get("Authorization", ""), "events": []}
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Write nothing: no request of this collector is written anywhere, headers least of all."""


@contextlib.contextmanager
def echoing_collector() -> Iterator[str]:
    """The address of a collector on this machine, running for as long as the block lasts."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), EchoingCollector)
    serving = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    serving.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/events"
    finally:
        server.shutdown()
        server.server_close()
        serving.join(PATIENCE)


async def test_a_local_collector_answering_with_a_header_as_the_stream_name_does_not_repeat_it(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    root: UserRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The same, through the HTTP client and the wire layer themselves, with a real collector."""
    caplog.set_level("DEBUG")
    with echoing_collector() as address:
        realtime_store.save_poller(
            poller(url=address, timeout_ms=10_000, headers={"Authorization": SECRET}), viewer=root
        )
        runner = RealtimePollerRunner(service, allow_loopback=True)
        try:
            outcome = await asyncio.wait_for(runner.poll_once("lab-poller"), PATIENCE)
        finally:
            await runner.aclose()

    assert (outcome.status, outcome.reason) == ("failed", "another_stream")
    nothing_of_the_header_is_said_in(runner, outcome, caplog)


# ---------------------------------------------------------------------------
# values that are nothing but whitespace, and how long striking values out takes
# ---------------------------------------------------------------------------


def test_twelve_whitespace_only_header_values_strike_nothing_out_of_a_message() -> None:
    """A value that is nothing but whitespace once struck the empty string out of a message,
    which put ``[redacted]`` between every two characters of it. Twelve such values made a
    message of three characters longer by a factor of eleven to the twelfth, and the poller
    that owned them never finished failing."""
    assert redact_values("err", [" "] * 12) == "err"
    for blank in ("", " ", "\u00a0", "\t", "\r\n", " \t\r\n"):
        assert redact_values("err err", [blank] * 12) == "err err"


def test_striking_values_out_of_a_message_takes_one_pass_and_never_grows_it_much() -> None:
    # One pass over the message: what is put in the place of a value is not struck into again.
    assert redact_values("red", ["r", "e", "d"]) == "[redacted]" * 3
    # A value is found wherever it was written, and once found it is gone.
    assert redact_values("refused " + "x" * 2_000, ["x", "refused"]) == (
        "[redacted] " + "[redacted]" * 2_000
    )
    assert redact_values("pass " * 20_000, ["pass"]) == "[redacted] " * 20_000
    # A value that is nothing but whitespace is no value to strike, so the spaces stay.
    said = redact_values("a b c abc", ["a", "b", "c", "abc", " ", ""])
    assert said == "[redacted] [redacted] [redacted] [redacted]"
    # Nothing can make the message longer than ten times itself, the length of "[redacted]".
    assert redact_values("abc" * 1_000, ["abc"]) == "[redacted]" * 1_000
    assert len("[redacted]" * 1_000) <= len("abc" * 1_000) * len("[redacted]")


def test_a_short_header_value_is_struck_out_even_inside_the_words_of_a_message() -> None:
    """Nothing of what a header holds is said, even when the value is so short that striking it
    out of a message strikes it out of ordinary words too."""
    assert redact_values("HTTP/1.1 200 OK", ["1"]) == "HTTP/[redacted].[redacted] 200 OK"


async def test_whitespace_only_header_values_on_a_failing_fetch_do_not_grow_what_is_said(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    lab: RealtimePollerConfig,
    root: UserRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    realtime_store.save_poller(
        poller(headers={"Authorization": SECRET, "X-Blank-1": " ", "X-Blank-2": "   "}),
        viewer=root,
    )

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {request.headers['authorization']!r}")

    runner, client = runner_for(service, handle)
    try:
        outcome = await asyncio.wait_for(runner.poll_once("lab-poller"), PATIENCE)
    finally:
        await client.aclose()

    assert (outcome.status, outcome.reason) == ("failed", "fetch_failed")
    assert outcome.error == "refused '[redacted]'"
    nothing_of_the_header_is_said_in(runner, outcome, caplog)
