"""The engine service: the ``ns-3 + 5G-LENA`` engine reached as a service of its own (ADR-0016).

Where the containerized engine is installed it is no longer started by the gateway, once for each
run. It runs beside the gateway as a service: in Kubernetes a deployment of its own, without a
network and without a service-account token; under Docker Compose a service that publishes no
port. The two exchange files through a work directory that both mount, and the service is reached
on a socket file in that directory, so that the engine needs no network. The service serves
several runs at once, each in a runner process of its own with a directory and a seed of its own;
nothing of one run is shared with another. The other side of the socket is
``engine_lena/src/wsim_lena_supervisor.py``.

:class:`LenaServiceSession` is one run's side of the conversation. It is to a served run what
:class:`~wsim.engine_lena.process.LenaProcess` is to a process the gateway started: the same nine
commands, carried over the socket instead of over a pipe. A run is addressed by the first line of
its connection, which names the run's directory — relative to the work directory, which both
mount at the same path — and its seed::

    {"open": 1, "work_dir": "runs/<name>", "seed": 42, "timeout_s": 300}

Everything else is the control protocol of :mod:`wsim.engine_lena.protocol`, unchanged.

:func:`ping_engine_service` asks the service what it is; it starts nothing, and it is how the
platform tells whether the engine can be run on a host where the service is what reaches it.
"""

from __future__ import annotations

import contextlib
import queue
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from wsim.contracts import (
    EngineExecutionError,
    EngineUnavailableError,
    SchemaValidationError,
    WsimError,
)
from wsim.engine_lena.process import read_chunk
from wsim.engine_lena.protocol import (
    MAX_FRAME_BYTES,
    PROTOCOL_VERSION,
    Hello,
    build_request,
    checked_hello,
    decode_frame,
    encode_frame,
    engine_failure,
    engine_unavailable,
    error_from_envelope,
    is_event,
    match_answer,
    required_member,
)

#: The version of the engine service's own protocol, which its ``ping`` and ``open`` carry.
SERVICE_PROTOCOL_VERSION = 1

#: What the engine service calls itself in its answer to ``ping``.
SERVICE_ID = "wsim-lena-supervisor"

#: How long connecting to the service may take.
CONNECT_TIMEOUT_S = 10.0

#: How long the reader thread is given to end once the connection has been closed.
_READER_JOIN_S = 5.0

_SHA256 = re.compile(r"^[0-9a-f]{64}$")

#: What an error envelope of the service says about a request that will have no answer, and the
#: reason the platform gives the same failure when it started the engine itself.
_SERVICE_REASONS = frozenset({"engine_exited", "timeout", "protocol_violation"})


@dataclass(frozen=True, slots=True)
class EngineServiceInfo:
    """What the engine service says about itself when it is asked."""

    runner: str
    """The engine program the service starts every run from."""
    runner_sha256: str | None
    """The SHA-256 of that program, which identifies the engine build.

    ``None`` when the service cannot read the program.
    """
    live_runs: int
    """How many runs the service was serving when it answered."""
    max_runs: int
    """How many runs the service serves at once."""

    @property
    def engine_digest(self) -> str:
        """What identifies the engine build a run on this service uses, as ``sha256:<hex>``.

        @raises EngineUnavailableError: when the service cannot read its engine program.
        """
        if self.runner_sha256 is None:
            raise engine_unavailable(
                f"the engine service cannot read the engine program '{self.runner}'",
                reason="engine_not_readable",
                runner=self.runner,
            )
        return "sha256:" + self.runner_sha256


def _unreachable(socket_path: Path, cause: str) -> EngineUnavailableError:
    return engine_unavailable(
        f"the engine service at '{socket_path}' cannot be reached: {cause}",
        reason="engine_service_unreachable",
        socket=str(socket_path),
        cause=cause,
    )


def _connect(socket_path: Path, timeout_s: float) -> socket.socket:
    """A connection to the engine service's socket.

    @raises EngineUnavailableError: when nothing answers on the socket.
    """
    try:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(timeout_s)
        connection.connect(str(socket_path))
    except OSError as error:
        raise _unreachable(socket_path, type(error).__name__) from error
    return connection


def _service_line(connection: socket.socket) -> bytes:
    """The one line the service writes in answer to a question; ``b""`` when it writes none."""
    try:
        return connection.makefile("rb").readline()
    except OSError:
        return b""


def ping_engine_service(
    socket_path: Path | str, *, timeout_s: float = CONNECT_TIMEOUT_S
) -> EngineServiceInfo:
    """Ask the engine service on ``socket_path`` what it is. Nothing is started.

    @raises EngineUnavailableError: when nothing answers on the socket, when what answers is not
        the engine service, or when it speaks another version of its protocol.
    """
    path = Path(socket_path)
    connection = _connect(path, timeout_s)
    try:
        try:
            connection.sendall(b'{"ping": 1}\n')
        except OSError as error:
            raise _unreachable(path, type(error).__name__) from error
        line = _service_line(connection)
    finally:
        connection.close()
    if not line:
        raise engine_unavailable(
            f"the engine service at '{path}' closed the connection without answering",
            reason="engine_service_unreachable",
            socket=str(path),
        )
    try:
        answer: dict[str, Any] = decode_frame(line)
    except WsimError as error:
        raise engine_unavailable(
            f"what listens on '{path}' does not speak the engine service's protocol",
            reason="engine_service_protocol_mismatch",
            socket=str(path),
        ) from error
    found = answer.get("protocol_version")
    if (
        answer.get("ok") is not True
        or answer.get("service") != SERVICE_ID
        or isinstance(found, bool)
        or found != SERVICE_PROTOCOL_VERSION
    ):
        raise engine_unavailable(
            f"what listens on '{path}' is not the engine service this gateway speaks with (it"
            f" names itself {answer.get('service')!r} at protocol {found!r}; this gateway speaks"
            f" {SERVICE_ID!r} at protocol {SERVICE_PROTOCOL_VERSION})",
            reason="engine_service_protocol_mismatch",
            socket=str(path),
            service=answer.get("service"),
            protocol_version=found,
            expected_protocol_version=SERVICE_PROTOCOL_VERSION,
        )
    digest = answer.get("runner_sha256")
    try:
        return EngineServiceInfo(
            runner=required_member(answer, "runner", kinds=str),
            runner_sha256=digest if isinstance(digest, str) and _SHA256.fullmatch(digest) else None,
            live_runs=required_member(answer, "live_runs", kinds=int),
            max_runs=required_member(answer, "max_runs", kinds=int),
        )
    except WsimError as error:
        raise engine_unavailable(
            f"the engine service at '{path}' did not say what it is: {error}",
            reason="engine_service_protocol_mismatch",
            socket=str(path),
        ) from error


class _EndOfStream(NamedTuple):
    """Put on the reader's queue when the service's side of the connection can no longer be read."""

    reason: str


def _deadline_error(command: str, budget: float) -> WsimError:
    return engine_failure(
        f"the engine did not answer '{command}' within {budget:g} s",
        reason="timeout",
        command=command,
        timeout_s=budget,
    )


class LenaServiceSession:
    """One run, served by the engine service, and driven one request at a time.

    Start it with :meth:`start`, which opens the run on the service, greets the engine and checks
    its greeting; then each :meth:`request` writes one request and returns the engine's answer.
    A request ends in :class:`~wsim.contracts.EngineExecutionError` when the service cannot be
    reached, closes the connection, stays silent past its deadline, or answers ``ok: false`` with
    a code the platform has no error of its own for; in every one of those cases the run has been
    ended on the service before the error is raised. A request the *caller* got wrong (a value
    JSON cannot write) raises ``SchemaValidationError`` and leaves the run open.

    The session is not thread-safe: one thread talks to the engine. :meth:`close` may be called
    from a ``finally`` block on that thread, more than once, and in any state.
    """

    def __init__(
        self,
        socket_path: Path | str,
        *,
        run_dir: Path,
        service_work_dir: Path,
        timeout_s: float,
        terminate_grace_s: float,
        command_timeouts: Mapping[str, float] | None = None,
        on_progress: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        """
        ``run_dir`` is the run's directory on this host, inside ``service_work_dir``, the work
        directory the gateway and the service both mount. The other arguments mean what they mean
        for :class:`~wsim.engine_lena.process.LenaProcess`.
        """
        if not timeout_s > 0.0 or terminate_grace_s < 0.0:
            raise ValueError("timeout_s must be positive and terminate_grace_s non-negative")
        self._socket_path = Path(socket_path)
        self._run_dir = Path(run_dir)
        self._service_work_dir = Path(service_work_dir)
        self._timeout_s = float(timeout_s)
        self._terminate_grace_s = float(terminate_grace_s)
        self._command_timeouts = dict(command_timeouts or {})
        self._on_progress = on_progress
        self._connection: socket.socket | None = None
        self._lines: queue.Queue[bytes | _EndOfStream] = queue.Queue()
        self._releasing = threading.Event()
        self._reader: threading.Thread | None = None
        self._requests_sent = 0
        self._hello: Hello | None = None
        self._progress: list[dict[str, Any]] = []
        self._ended = False
        self._closed = False
        self._pid: int | None = None
        self._exit_code: int | None = None
        self._stderr = ""

    def __repr__(self) -> str:
        state = "not started" if self._connection is None else "open" if self.alive else "ended"
        return f"{type(self).__name__}({str(self._socket_path)!r}, {state})"

    # -- what the outside may read -------------------------------------------------------------

    @property
    def hello(self) -> Hello | None:
        """What the engine said about itself when it was greeted."""
        return self._hello

    @property
    def alive(self) -> bool:
        """Whether the run is still served: the connection is open, and not yet ended."""
        return self._connection is not None and not self._ended and not self._closed

    @property
    def exit_code(self) -> int | None:
        """The engine's exit code, once the service reported that it exited; ``None`` before."""
        return self._exit_code

    @property
    def stderr(self) -> str:
        """The end of the engine's stderr, once the service reported it with a failure."""
        return self._stderr

    @property
    def progress(self) -> list[dict[str, Any]]:
        """The event frames the engine wrote while its last request was being answered."""
        return list(self._progress)

    @property
    def requests_sent(self) -> int:
        """How many requests, ``hello`` included, have been written to the engine."""
        return self._requests_sent

    @property
    def pid(self) -> int | None:
        """The id of the engine's process on the service, once the run is opened."""
        return self._pid

    # -- the conversation ----------------------------------------------------------------------

    def start(self, *, run_id: str, seed: int) -> Hello:
        """Open the run on the engine service, greet the engine and return what it says of itself.

        @raises EngineUnavailableError: when the service cannot be reached, refuses the run, or
            sees the run's directory at another path than the gateway does.
        @raises SchemaValidationError: when the seed is not a 64-bit unsigned integer.
        @raises EngineExecutionError: when the service or the engine ends or stays silent instead
            of greeting, or greets with another protocol version or another seed than this run's.
            In each of those cases the run has been closed on the service first.
        """
        if self._connection is not None:
            raise engine_failure(
                "this run was already opened on the engine service", reason="already_started"
            )
        # The rule of the seed is the backend's, and the backend is built on this module's ping.
        from wsim.engine_lena.backend import check_seed

        relative = self._relative_run_dir()
        try:
            connection = _connect(self._socket_path, min(self._timeout_s, CONNECT_TIMEOUT_S))
        except EngineUnavailableError as error:
            raise self._abort(error) from error
        self._connection = connection
        self._start_reader()
        try:
            self._open(relative, check_seed(seed))
            greeting = self.request(
                "hello", {"protocol_version": PROTOCOL_VERSION, "run_id": run_id, "seed": seed}
            )
            self._hello = checked_hello(greeting, seed=seed)
        except WsimError as error:
            raise self._abort(error) from error
        assert self._hello is not None  # checked_hello returned
        return self._hello

    def request(self, command: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Write ``command`` to the engine and return its answer.

        @raises SchemaValidationError: when the command is not one of the nine, or the request
            holds a value JSON cannot write. The run is left open: nothing was written.
        @raises EngineUnavailableError: when the run was never opened, or the service cannot be
            reached.
        @raises EngineExecutionError: when the service ends the run — the engine failed, broke the
            protocol, exited or stayed silent past its deadline — or when the engine answered
            ``ok: false``; the platform error that matches the engine's own ``error_code`` when it
            refused a command.
        """
        req_id = self._requests_sent + 1
        data = encode_frame(build_request(req_id, command, payload))
        self._require_open(command)
        budget = self._budget(command)
        try:
            answer = self._exchange(req_id, command, data, budget)
        except WsimError as error:
            raise self._abort(error) from error
        self._requests_sent = req_id
        return answer

    def close(self) -> int | None:
        """End the run: ask the engine to stop, then close the connection.

        The service ends the run when its connection closes, whether or not the engine answered
        ``shutdown``. Safe to call more than once, and before the run was opened (nothing then
        happens and ``None`` is returned). The engine's exit code is not the gateway's to read:
        ``None`` is returned unless the service reported one.
        """
        connection = self._connection
        if connection is None or self._closed:
            return self._exit_code
        if not self._ended:
            req_id = self._requests_sent + 1
            with contextlib.suppress(WsimError):
                self._exchange(
                    req_id,
                    "shutdown",
                    encode_frame(build_request(req_id, "shutdown")),
                    self._terminate_grace_s,
                )
                self._requests_sent = req_id
        self._disconnect()
        return self._exit_code

    # -- internals: opening a run ---------------------------------------------------------------

    def _relative_run_dir(self) -> str:
        """The run's directory as the service is asked for it: relative to the work directory."""
        root = self._service_work_dir.resolve()
        directory = self._run_dir.resolve()
        if directory == root or not directory.is_relative_to(root):
            raise engine_failure(
                f"the run's directory '{self._run_dir}' is not inside the engine service's work"
                f" directory '{self._service_work_dir}'",
                reason="path_outside_workspace",
                path=str(self._run_dir),
                service_work_dir=str(self._service_work_dir),
            )
        return directory.relative_to(root).as_posix()

    def _open(self, relative: str, seed: int) -> None:
        """Open the run on the service: its directory, its seed and how long a request may take."""
        deadline = time.monotonic() + self._timeout_s
        largest = max([self._timeout_s, *self._command_timeouts.values()])
        frame = {
            "open": SERVICE_PROTOCOL_VERSION,
            "work_dir": relative,
            "seed": seed,
            "timeout_s": largest,
        }
        self._send(encode_frame(frame), deadline, "open", self._timeout_s)
        item = self._next_line(deadline, "open", self._timeout_s)
        try:
            answer = decode_frame(item)
        except WsimError as error:
            raise engine_unavailable(
                "what answered on the engine service's socket is not a frame of its protocol",
                reason="engine_service_protocol_mismatch",
                socket=str(self._socket_path),
            ) from error
        if answer.get("ok") is not True:
            raise self._refused(answer)
        found = required_member(answer, "work_dir", kinds=str)
        if Path(found).resolve() != self._run_dir.resolve():
            raise engine_unavailable(
                "the engine service sees the run's directory at another path than the gateway"
                " does: the gateway and the engine service must mount the work directory at the"
                " same path",
                reason="service_path_mismatch",
                gateway_path=str(self._run_dir.resolve()),
                service_path=found,
            )
        self._pid = required_member(answer, "pid", kinds=int)

    def _refused(self, answer: Mapping[str, Any]) -> WsimError:
        """The platform's error for a run the service would not open."""
        code = answer.get("error_code")
        message = answer.get("message")
        text = message if isinstance(message, str) and message else "(it gave no message)"
        details = answer.get("details")
        reported = dict(details) if isinstance(details, dict) else {}
        if code == "SCHEMA_VALIDATION_ERROR":
            return SchemaValidationError(
                f"the engine service refused the run: {text}",
                details={**reported, "engine_error_code": code},
            )
        if code == "ENGINE_UNAVAILABLE":
            reason = reported.get("reason")
            return engine_unavailable(
                f"the engine service refused the run: {text}",
                reason=reason if isinstance(reason, str) else "engine_service_refused",
                socket=str(self._socket_path),
                engine_details=reported,
            )
        return engine_failure(
            f"the engine service refused the run: {text}",
            reason="engine_service_refused",
            engine_error_code=code if isinstance(code, str) else None,
            engine_details=reported,
        )

    # -- internals: one request ----------------------------------------------------------------

    def _budget(self, command: str) -> float:
        return float(self._command_timeouts.get(command, self._timeout_s))

    def _require_open(self, command: str) -> socket.socket:
        if not self.alive or self._connection is None:
            raise engine_failure(
                f"'{command}' cannot be sent: the engine service no longer serves this run",
                reason="engine_not_running",
                command=command,
            )
        return self._connection

    def _exchange(self, req_id: int, command: str, data: bytes, budget: float) -> dict[str, Any]:
        """Write one request and return the answer to it, or say why there is none."""
        deadline = time.monotonic() + budget
        self._progress.clear()
        self._send(data, deadline, command, budget)
        while True:
            item = self._next_line(deadline, command, budget)
            frame = decode_frame(item)
            if is_event(frame):
                event = dict(frame)
                self._progress.append(event)
                if self._on_progress is not None:
                    self._on_progress(event)
                continue
            answer = match_answer(frame, req_id=req_id, command=command)
            if not answer["ok"]:
                raise self._engine_error(answer, command)
            return answer

    def _next_line(self, deadline: float, command: str, budget: float) -> bytes:
        """The next line the service wrote before ``deadline``, or an error saying why not."""
        try:
            item = self._lines.get(timeout=max(deadline - time.monotonic(), 0.0))
        except queue.Empty as error:
            raise _deadline_error(command, budget) from error
        if isinstance(item, bytes):
            return item
        if item.reason == "frame_too_large":
            raise engine_failure(
                f"the engine wrote more than {MAX_FRAME_BYTES} bytes without a line break while"
                f" answering '{command}'",
                reason="protocol_violation",
                violation="frame_too_large",
                command=command,
            )
        raise self._lost(command)

    def _send(self, data: bytes, deadline: float, command: str, budget: float) -> None:
        """Write one request to the service, within the time left of its deadline."""
        connection = self._require_open(command)
        try:
            connection.settimeout(max(deadline - time.monotonic(), 0.001))
            connection.sendall(data)
        except TimeoutError as error:
            raise _deadline_error(command, budget) from error
        except OSError as error:
            raise self._lost(command, type(error).__name__) from error

    def _engine_error(self, answer: Mapping[str, Any], command: str) -> WsimError:
        """The platform's error for an answer of ``ok: false``.

        When the service itself ended the run — the engine exited, or a request waited too long —
        its envelope says so under ``details.reason``, and the error is the one the gateway raises
        when it started the engine itself and the same thing happened.
        """
        details = answer.get("details")
        reported = details if isinstance(details, dict) else {}
        reason = reported.get("reason")
        message = answer.get("message")
        text = (
            message if isinstance(message, str) and message else f"the engine refused '{command}'"
        )
        code = reported.get("exit_code")
        self._exit_code = code if isinstance(code, int) and not isinstance(code, bool) else None
        stderr = reported.get("stderr")
        self._stderr = stderr if isinstance(stderr, str) else ""
        if reason in _SERVICE_REASONS:
            return EngineExecutionError(
                text, details={"reason": str(reason), "command": command, **reported}
            )
        return error_from_envelope(answer, command=command)

    def _lost(self, command: str, cause: str = "closed") -> WsimError:
        """The service's side of the connection ended while ``command`` was outstanding."""
        return engine_failure(
            f"the engine service's connection of this run ended ({cause}) before '{command}'"
            " was answered",
            reason="engine_exited",
            command=command,
            exit_code=self._exit_code,
            stderr=self._stderr,
        )

    def _abort(self, error: WsimError) -> WsimError:
        """Close the run — the service ends it with the connection — and return ``error``."""
        self._disconnect()
        error.details.setdefault("stderr", self._stderr)
        if self._exit_code is not None:
            error.details.setdefault("exit_code", self._exit_code)
        return error

    def _disconnect(self) -> None:
        """Close the connection and let the reader thread end."""
        connection, self._connection = self._connection, None
        self._closed = True
        self._releasing.set()
        if connection is not None:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
        reader = self._reader
        if reader is not None:
            reader.join(timeout=_READER_JOIN_S)
        if connection is not None:
            with contextlib.suppress(OSError):
                connection.close()

    # -- internals: reading --------------------------------------------------------------------

    def _start_reader(self) -> None:
        connection = self._connection
        assert connection is not None  # called right after the connection was made
        reader = threading.Thread(
            target=self._pump, args=(connection,), name="wsim-lena-service-reader", daemon=True
        )
        self._reader = reader
        reader.start()

    def _pump(self, connection: socket.socket) -> None:
        """Hand the waiting thread every complete line the service writes, then one end marker."""
        reason = "closed"
        pending = bytearray()
        try:
            while not self._releasing.is_set():
                chunk = read_chunk(connection)
                if chunk is None:
                    break
                if not chunk:
                    continue
                pending += chunk
                start = 0
                while (end := pending.find(b"\n", start)) >= 0:
                    self._lines.put(bytes(pending[start:end]))
                    start = end + 1
                if start:
                    del pending[:start]
                if len(pending) > MAX_FRAME_BYTES:
                    reason = "frame_too_large"
                    break
        except (OSError, ValueError):
            pass  # the socket closed under us: that is the end of the stream as well
        finally:
            self._ended = True
            self._lines.put(_EndOfStream(reason))


__all__ = [
    "SERVICE_ID",
    "SERVICE_PROTOCOL_VERSION",
    "EngineServiceInfo",
    "LenaServiceSession",
    "ping_engine_service",
]
