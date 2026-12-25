"""The guard on where a poller may fetch from, and the poller that fetches there."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import ConfigDict

from wsim.contracts import (
    FrozenModel,
    RealtimeIngestResult,
    RealtimePollerConfig,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.realtime.service import RealtimeIngestService
from wsim.realtime.store import check_poller_headers

#: The most bytes one fetch may answer with.
MAX_POLL_RESPONSE_BYTES = 8 * 1024 * 1024

logger = logging.getLogger(__name__)

#: What is written in the place of a header's value, wherever one would have been said.
REDACTED = "[redacted]"

Resolver = Callable[[str], Iterable[str]]
"""Resolves a host to the addresses it names; raises ``OSError`` when it names none."""


def system_resolver(host: str) -> tuple[str, ...]:
    """The addresses the host is known by on this machine, as the platform would connect."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return tuple(addresses)


@dataclass(frozen=True)
class PollerTarget:
    """An address a poller may fetch from, with every address its host names.

    ``addresses`` are the addresses ``host`` was found at, each one checked: every one of them is
    a public address, or a loopback address where that was allowed. A poller connects to one of
    them and to no other.
    """

    url: str
    scheme: str
    host: str
    port: int | None
    addresses: tuple[str, ...]


def validate_poller_url(
    url: str, *, allow_loopback: bool = False, resolver: Resolver | None = None
) -> PollerTarget:
    """Refuse every address a poller must not fetch from; return the public hosts it names.

    A poller makes the gateway send a request to an address, so the address must be ``http`` or
    ``https``, must carry no user or password, and must name a host whose every
    address is public. Refused are the loopback, private, link-local (the cloud metadata address
    among them), shared, multicast, unspecified and reserved ranges of both address families, an
    IPv4 address inside an IPv6 one, and a host that cannot be resolved.

    ``allow_loopback`` admits the loopback addresses alone, for a gateway that is tried against a
    collector on its own machine. Every other forbidden range stays forbidden.

    ``resolver`` looks the host up; the platform's own resolver is used when none is given. A host
    is looked up even when it is written like a number, because an older spelling of an address
    is a name to the resolver and an address to whoever connects to it.

    A refusal is a :class:`SchemaValidationError`. It names the host and the reason, and never
    repeats the address, so that it cannot repeat credentials either.
    """
    if any(
        ord(character) < 32 or ord(character) == 127 or character.isspace() for character in url
    ):
        raise _refused("invalid_url")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise _refused("unsupported_scheme")
    if parts.username is not None or parts.password is not None:
        raise _refused("credentials_in_url")
    try:
        port = parts.port
    except ValueError:
        raise _refused("invalid_port") from None
    host = parts.hostname
    if not host:
        raise _refused("missing_host")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        addresses = _resolved(host, resolver if resolver is not None else system_resolver)
    else:
        addresses = (str(literal),)
    for address in addresses:
        kind = forbidden_kind(ipaddress.ip_address(address), allow_loopback=allow_loopback)
        if kind is not None:
            raise _refused("blocked_address", host=host, address=address, address_kind=kind)
    return PollerTarget(url=url, scheme=parts.scheme, host=host, port=port, addresses=addresses)


def _resolved(host: str, resolver: Resolver) -> tuple[str, ...]:
    """The addresses ``resolver`` names for ``host``, each once, in the order it named them."""
    try:
        found = tuple(resolver(host))
    except OSError:
        raise _refused("unresolvable_host", host=host) from None
    addresses: list[str] = []
    for text in found:
        try:
            address = str(ipaddress.ip_address(text))
        except ValueError:
            raise _refused("invalid_address", host=host) from None
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise _refused("unresolvable_host", host=host)
    return tuple(addresses)


_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _networks(specifications: tuple[tuple[str, str], ...]) -> tuple[tuple[_Network, str], ...]:
    return tuple(
        (ipaddress.ip_network(specification, strict=False), kind)
        for specification, kind in specifications
    )


_V4_FORBIDDEN = _networks(
    (
        ("0.0.0.0/8", "this_network"),
        ("10.0.0.0/8", "private"),
        ("100.64.0.0/10", "shared"),
        ("127.0.0.0/8", "loopback"),
        ("169.254.0.0/16", "link_local"),
        ("172.16.0.0/12", "private"),
        ("192.0.0.0/24", "reserved"),
        ("192.0.2.0/24", "documentation"),
        ("192.168.0.0/16", "private"),
        ("198.18.0.0/15", "benchmarking"),
        ("198.51.100.0/24", "documentation"),
        ("203.0.113.0/24", "documentation"),
        ("224.0.0.0/4", "multicast"),
        ("240.0.0.0/4", "reserved"),
    )
)
_V6_FORBIDDEN = _networks(
    (
        ("::/128", "unspecified"),
        ("::1/128", "loopback"),
        ("::/96", "reserved"),
        ("64:ff9b:1::/48", "reserved"),
        ("100::/64", "reserved"),
        ("2001::/32", "reserved"),
        ("2001:2::/48", "benchmarking"),
        ("2001:10::/28", "reserved"),
        ("2001:20::/28", "reserved"),
        ("2001:db8::/32", "documentation"),
        ("2002::/16", "reserved"),
        ("fc00::/7", "private"),
        ("fe80::/10", "link_local"),
        ("fec0::/10", "reserved"),
        ("ff00::/8", "multicast"),
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_V4_LOW_BITS = 0xFFFFFFFF


def forbidden_kind(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool
) -> str | None:
    """Why a poller must not fetch from ``address``, or ``None`` when it may.

    ``allow_loopback`` forgives a loopback address and nothing else.
    """
    embedded: ipaddress.IPv4Address | None = None
    if isinstance(address, ipaddress.IPv6Address):
        # An IPv4 address written inside an IPv6 one is that IPv4 address.
        embedded = address.ipv4_mapped
        if embedded is None and address in _NAT64:
            embedded = ipaddress.IPv4Address(int(address) & _V4_LOW_BITS)
        if embedded is None:
            return _kind_in(address, _V6_FORBIDDEN, allow_loopback)
        address = embedded
    if address.is_unspecified:
        return "unspecified"
    return _kind_in(address, _V4_FORBIDDEN, allow_loopback)


def _kind_in(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    forbidden: tuple[tuple[_Network, str], ...],
    allow_loopback: bool,
) -> str | None:
    for network, kind in forbidden:
        if address in network:
            return None if (allow_loopback and kind == "loopback") else kind
    return None


def _refused(reason: str, **details: str) -> SchemaValidationError:
    said = {
        "unsupported_scheme": "a poller fetches from an http or https address, and this one names"
        " another scheme or none",
        "missing_host": "a poller address names no host",
        "credentials_in_url": "a poller address must not carry a user or a password;"
        " they belong in the poller's headers",
        "invalid_url": "a poller address is malformed",
        "invalid_port": "the port of a poller address is not a port from 0 to 65535",
        "unresolvable_host": "the host of a poller address cannot be resolved",
        "invalid_address": "the host of a poller address was resolved to something that is not an"
        " address",
    }.get(reason)
    if said is None:
        said = (
            f"the host of a poller address is at {details['address']}, a"
            f" {details['address_kind'].replace('_', ' ')} address, and a poller must not fetch"
            " from there"
        )
    return SchemaValidationError(said, details={"reason": reason, **details})


class PollerOutcome(FrozenModel):
    """How one fetch of one poller ended. It never says what a header held."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    poller_id: str
    stream_id: str
    status: Literal["polled", "skipped", "failed"]
    http_status: int | None = None
    result: RealtimeIngestResult | None = None
    reason: str = ""
    error_code: str = ""
    error: str = ""


class RealtimePollerRunner:
    """Fetches the events of each poller's stream on the poller's period, and takes them in.

    Every fetch checks the poller's address again with :func:`validate_poller_url`, and then
    connects to one of the addresses that check found. So the fetch goes to an address that was
    checked for that fetch, whatever the poller's host answers with at another moment. The
    request names the poller's host, and a redirect is not followed, since a redirect would
    carry the poller, and its headers, to an address that was never checked. An answer is read
    only up to :data:`MAX_POLL_RESPONSE_BYTES`.

    A fetch that fails never raises out of :meth:`poll_once`: the outcome says how it ended, and
    the next fetch is tried all the same. No outcome and no log line says what a poller's
    headers hold.

    ``client`` is the ``httpx`` client the fetches are made with; the runner makes one, which
    follows no redirect and reads no proxy setting from the environment, where none is given.
    ``monotonic`` and ``sleep`` are the clock the loop schedules by and the way it waits, for a
    test that needs the schedule to be exact.
    """

    #: How long the loop waits before it looks for pollers again, when there are none to run.
    IDLE_WAIT_S = 1.0

    def __init__(
        self,
        service: RealtimeIngestService,
        *,
        client: httpx.AsyncClient | None = None,
        resolver: Resolver | None = None,
        allow_loopback: bool = False,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._service = service
        self._resolver = resolver
        self._allow_loopback = allow_loopback
        self._monotonic: Callable[[], float] = (
            monotonic if monotonic is not None else time.monotonic
        )
        self._sleep: Callable[[float], Awaitable[None]] = (
            sleep if sleep is not None else asyncio.sleep
        )
        self._client = client
        self._makes_client = client is None
        self._closed = False
        self._lock = threading.Lock()
        self._outcomes: dict[str, PollerOutcome] = {}
        self._periods: dict[str, float] = {}

    def __repr__(self) -> str:
        return f"{type(self).__name__}(closed={self._closed})"

    @property
    def client(self) -> httpx.AsyncClient:
        """The client fetches are made with; the runner makes it the first time it is asked for."""
        if self._client is None:
            if self._closed:
                raise RuntimeError("a closed runner fetches nothing; make another runner")
            self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False)
        return self._client

    @property
    def closed(self) -> bool:
        """Whether the runner was closed, and fetches no more."""
        return self._closed

    def last_outcome(self, poller_id: str) -> PollerOutcome | None:
        """How the poller's last fetch ended, or ``None`` before its first."""
        with self._lock:
            return self._outcomes.get(poller_id)

    async def aclose(self) -> None:
        """Close the client the runner made; a client it was given stays open."""
        client, self._client = self._client, None
        self._closed = True
        if client is not None and self._makes_client:
            await client.aclose()

    async def __aenter__(self) -> RealtimePollerRunner:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # -- one fetch -------------------------------------------------------------

    async def poll_once(self, poller_id: str) -> PollerOutcome:
        """Fetch one poller's stream once; say what became of the fetch.

        An unknown poller is not found (:class:`ResourceNotFoundError`). A disabled poller is
        skipped. Anything else that goes wrong is said in the outcome, which never raises.
        """
        config = self._service.store.poller_config(poller_id)
        stream_id = config.stream_id
        if not config.enabled:
            return self._remember(
                PollerOutcome(
                    poller_id=poller_id,
                    stream_id=stream_id,
                    status="skipped",
                    reason="poller_disabled",
                )
            )
        with self._lock:
            self._periods[poller_id] = config.poll_interval_ms / 1_000.0
        # What the headers hold is not said, wherever the fetch ends up saying why it failed.
        # A value that is nothing but whitespace holds nothing, and there is nothing to unsay.
        unsaid = tuple(value for value in config.headers.values() if value.strip())
        try:
            # Checked again here, since a poller stored before the store checked headers, or by
            # another hand, may hold a header that cannot be sent.
            check_poller_headers(config.headers)
        except SchemaValidationError as exc:
            # The refusal names the header, and nothing of what it held.
            return self._remember(
                self._failed(
                    poller_id,
                    stream_id,
                    "illegal_header",
                    unsaid,
                    message=exc.message,
                    error_code=exc.error_code,
                )
            )
        try:
            outcome = await self._fetch(config)
        except _FetchFailed as failed:
            outcome = self._failed(
                poller_id,
                stream_id,
                failed.reason,
                unsaid,
                message=failed.message,
                error_code=failed.error_code,
                http_status=failed.http_status,
            )
        except Exception as exc:
            # One poller's trouble must not stop the gateway's other pollers.
            outcome = self._failed(
                poller_id, stream_id, "poll_failed", unsaid, message=f"{type(exc).__name__}: {exc}"
            )
        return self._remember(outcome)

    def _failed(
        self,
        poller_id: str,
        stream_id: str,
        reason: str,
        unsaid: tuple[str, ...],
        *,
        message: str = "",
        error_code: str = "",
        http_status: int | None = None,
    ) -> PollerOutcome:
        """The outcome of a fetch that failed.

        This is the one place a failure is written down, and what the poller's headers hold
        (``unsaid``) is taken out of every message here, whatever wrote the message. A message
        of the platform's own can hold a header's value as well as a transport's can: a
        collector may answer with the Authorization header it was sent, and the refusal of such
        an answer repeats it. So nothing reaches the outcome, or the log, unscrubbed.
        """
        outcome = PollerOutcome(
            poller_id=poller_id,
            stream_id=stream_id,
            status="failed",
            http_status=http_status,
            reason=reason,
            error_code=error_code,
            error=redact_values(message, unsaid),
        )
        logger.warning(
            "poller %s of stream %s failed to fetch (%s): %s",
            poller_id,
            stream_id,
            outcome.reason,
            outcome.error,
        )
        return outcome

    async def _fetch(self, config: RealtimePollerConfig) -> PollerOutcome:
        """Fetch once and take in what was answered; raise :class:`_FetchFailed` when it cannot."""
        poller_id, stream_id = config.poller_id, config.stream_id
        try:
            stream = self._service.store.stream_config(config.stream_id)
        except ResourceNotFoundError as exc:
            raise _FetchFailed(
                "stream_not_configured", error_code=exc.error_code, message=exc.message
            ) from None
        if not stream.enabled:
            return PollerOutcome(
                poller_id=poller_id, stream_id=stream_id, status="skipped", reason="stream_disabled"
            )
        try:
            target = validate_poller_url(
                config.url, allow_loopback=self._allow_loopback, resolver=self._resolver
            )
        except SchemaValidationError as exc:
            raise _FetchFailed(
                str(exc.details.get("reason", "unsafe_address")),
                error_code=exc.error_code,
                message=exc.message,
            ) from None
        url, headers, extensions = _aimed_at(target, config.headers)
        try:
            request = self.client.build_request(
                "GET",
                url,
                headers=headers,
                timeout=httpx.Timeout(config.timeout_ms / 1_000.0),
                extensions=extensions,
            )
            response = await self.client.send(request, stream=True, follow_redirects=False)
        except httpx.LocalProtocolError:
            # The library that puts a request on the wire refuses a header it cannot send, and
            # its refusal repeats the header as bytes. That message is not repeated here.
            raise _FetchFailed(
                "illegal_header",
                error_code="SCHEMA_VALIDATION_ERROR",
                message="the HTTP library refused the headers of this poller, which cannot be"
                " sent as they are stored",
            ) from None
        except httpx.TimeoutException:
            raise _FetchFailed(
                "timeout",
                message=f"the collector did not answer within {config.timeout_ms} ms",
            ) from None
        except httpx.HTTPError as exc:
            # Scrubbed where every failure is written down, with the poller's header values.
            raise _FetchFailed("fetch_failed", message=str(exc) or type(exc).__name__) from None
        try:
            if not 200 <= response.status_code < 300:
                raise _FetchFailed(
                    "http_status",
                    http_status=response.status_code,
                    message=f"the collector answered {response.status_code}",
                )
            body = await _read_up_to(response)
        finally:
            # A streamed answer holds its connection until it is closed, read whole or not.
            await response.aclose()
        try:
            result = self._service.ingest_ndjson(
                config.stream_id, body, source_kind=stream.source_kind
            )
        except (SchemaValidationError, SemanticValidationError) as exc:
            raise _FetchFailed(
                str(exc.details.get("reason", "not_taken_in")),
                error_code=exc.error_code,
                message=exc.message,
            ) from None
        return PollerOutcome(
            poller_id=poller_id,
            stream_id=stream_id,
            status="polled",
            http_status=response.status_code,
            result=result,
        )

    def _remember(self, outcome: PollerOutcome) -> PollerOutcome:
        with self._lock:
            self._outcomes[outcome.poller_id] = outcome
        return outcome

    # -- the loop --------------------------------------------------------------

    async def run_forever(self) -> None:
        """Poll every enabled poller on its own period until the task is cancelled.

        Each poller is fetched as soon as the loop finds it, and then again once its period has
        passed since its last fetch ended, so a slow fetch never overlaps itself.
        Pollers are looked up again on every turn, so one stored, disabled or removed while the
        loop runs is picked up, left alone or forgotten. A poller whose fetch fails is fetched
        again on its next period like any other.
        """
        next_due: dict[str, float] = {}
        while True:
            pollers = self._service.store.poller_ids()
            now = self._monotonic()
            for poller_id in pollers:
                if next_due.get(poller_id, now) <= now:
                    try:
                        await self.poll_once(poller_id)
                    except ResourceNotFoundError:
                        # Removed between being listed and being fetched.
                        continue
                    next_due[poller_id] = self._monotonic() + self._periods.get(
                        poller_id, self.IDLE_WAIT_S
                    )
            for forgotten in [poller_id for poller_id in next_due if poller_id not in pollers]:
                del next_due[forgotten]
                self._periods.pop(forgotten, None)
            if not pollers:
                await self._sleep(self.IDLE_WAIT_S)
                continue
            # A poller that was listed and then removed before it was fetched has no schedule
            # yet; it is looked for again at once, and found gone on the next turn.
            wake_at = min(next_due.get(poller_id, now) for poller_id in pollers)
            await self._sleep(max(wake_at - self._monotonic(), 0.0))


class _FetchFailed(Exception):
    """How a fetch failed, in a message of its own: the poller's headers are read only when the
    outcome that carries it is written."""

    def __init__(
        self,
        reason: str,
        *,
        message: str = "",
        error_code: str = "",
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.error_code = error_code
        self.http_status = http_status


def _aimed_at(
    target: PollerTarget, headers: Mapping[str, str]
) -> tuple[str, dict[str, str], dict[str, str]]:
    """Where a fetch of ``target`` is sent: to an address that was checked, naming the host."""
    parts = urlsplit(target.url)
    address = target.addresses[0]
    netloc = f"[{address}]" if ":" in address else address
    host = f"[{target.host}]" if ":" in target.host else target.host
    if target.port is not None:
        netloc += f":{target.port}"
        host += f":{target.port}"
    url = urlunsplit((target.scheme, netloc, parts.path or "/", parts.query, ""))
    # Over TLS the poller's host is named, so that its certificate is read against that host.
    extensions = {"sni_hostname": target.host} if target.scheme == "https" else {}
    # Which host the request names follows from the address that was checked. A Host header
    # given to the poller, in whatever spelling of the name, would add a second name to the
    # request, so none of them is sent.
    given = {name: value for name, value in headers.items() if name.lower() != "host"}
    return url, {**given, "Host": host}, extensions


async def _read_up_to(response: httpx.Response) -> bytes:
    """The body of ``response``, once it is no larger than a fetch may answer with."""
    declared = response.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_POLL_RESPONSE_BYTES:
        raise _FetchFailed("response_too_large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_POLL_RESPONSE_BYTES:
            # Stop reading here: the rest of a larger answer is never pulled in.
            raise _FetchFailed("response_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def redact_values(text: str, values: Iterable[str]) -> str:
    """``text`` with every one of ``values`` taken out of it, however it was written there.

    A value can be repeated in a message in more shapes than the one it was given in: as Python
    writes text (:func:`repr`), as it writes text without its letters (:func:`ascii`), or as a
    library that handles bytes writes them (the ``repr`` of the UTF-8 bytes, where a line break
    is two characters and a letter outside ASCII is escaped byte by byte). Each of these shapes
    is taken out, and so is each line of a value that holds a line break, and the value without
    the whitespace a library strips from the ends of a header.

    A value that is empty or nothing but whitespace strikes nothing out. There is nothing in it
    to keep from being said, and matching it would put ``[redacted]`` between every two
    characters of the message.

    The text is gone over once. Every shape is looked for at each place in turn, the longest
    first, and what is put in the place of a value is not gone over again, so the message can
    grow by no more than the length of ``[redacted]`` for each of its characters.
    """
    shapes: set[str] = set()
    for value in values:
        pieces = {value, value.strip()}
        pieces.update(line.strip() for line in re.split(r"[\r\n]+", value))
        for piece in pieces:
            if not piece.strip():
                continue
            encoded = piece.encode("utf-8", "replace")
            shapes.update((piece, repr(piece)[1:-1], ascii(piece)[1:-1], repr(encoded)[2:-1]))
    # The longest first: where two shapes begin at the same place, the longer one is taken. The
    # order is the same whatever order the shapes were collected in.
    spelled = sorted(
        (shape for shape in shapes if shape.strip()), key=lambda shape: (-len(shape), shape)
    )
    if not spelled:
        return text
    struck = re.compile("|".join(re.escape(shape) for shape in spelled))
    return struck.sub(REDACTED, text)
