"""``LenaProcess``: one engine process, driven one command at a time.

The engine is a child process — the runner itself, or the Docker client that starts it in a
container — and :class:`LenaProcess` owns the conversation with it (see
:mod:`wsim.engine_lena.protocol` for the frames).

Three things keep a run from hanging:

* the engine's stdout and stderr are each read by a thread of their own, so an engine that
  writes a lot of diagnostics cannot block on a full pipe, and an engine that closes its output
  or dies is noticed at once;
* every command has a wall-clock deadline that covers writing the request and reading its
  answer, so an engine that stops reading, or never answers, ends the run instead of holding it;
* the last 64 KiB of stderr are kept while the engine runs, and reported with an error.

Whatever goes wrong, the process is not left behind. It is asked to stop, given a grace period
to do so, terminated, and killed if even that fails; and in Docker mode the container is then
removed by name, because a Docker client that is killed does not take its container with it. An
error that says the engine failed is raised only after all of that.
"""

from __future__ import annotations

import codecs
import contextlib
import os
import queue
import select
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from io import BufferedReader
from typing import IO, Any, NamedTuple, Protocol, cast

from wsim.contracts import EngineExecutionError, EngineUnavailableError, WsimError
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
)

#: At most this many characters of the engine's stderr are kept, and reported with an error.
STDERR_RING_CHARS = 64 * 1024

_READ_CHUNK_BYTES = 64 * 1024
#: How long a reader thread waits for the engine to write before it looks again, so that it
#: notices a stop in progress instead of sitting in a read it cannot leave.
_POLL_INTERVAL_S = 0.1
#: How long each reader thread is given to end once the engine has stopped.
_READER_JOIN_S = 5.0

#: Exit codes of the Docker client that mean the container could not be started at all.
_CLIENT_START_FAILURES = frozenset({125, 126, 127})

_STDOUT_THREAD = "wsim-lena-stdout"
_STDERR_THREAD = "wsim-lena-stderr"
_STDIN_THREAD = "wsim-lena-stdin"

_POSIX = os.name == "posix"


class _EndOfStream(NamedTuple):
    """Put on the stdout queue when the engine's output can no longer be read."""

    reason: str


class EngineConversation(Protocol):
    """What the adapter asks of its conversation with one engine, whoever carries it.

    :class:`LenaProcess` is the conversation with a process the gateway started — the runner on the
    host, or a container for the run. :class:`~wsim.engine_lena.service.LenaServiceSession` is the
    same conversation with a run the engine service serves (ADR-0016). Both end the run before
    they raise an error that says the engine failed.
    """

    def start(self, *, run_id: str, seed: int) -> Hello: ...

    def request(self, command: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]: ...

    def close(self) -> int | None: ...

    @property
    def alive(self) -> bool: ...

    @property
    def exit_code(self) -> int | None: ...

    @property
    def stderr(self) -> str: ...


def read_chunk(stream: IO[bytes] | socket.socket) -> bytes | None:
    """Read what an engine, or the engine service, has written on ``stream``.

    Returns the bytes, ``b""`` when nothing arrived in the moment it waited, or ``None`` when the
    other end closed the stream. The wait is short and repeated, so that a thread calling this
    never sits in a read it cannot leave.
    """
    if not _POSIX:  # select waits for sockets only there; the engine is a POSIX process
        if isinstance(stream, socket.socket):
            return stream.recv(_READ_CHUNK_BYTES) or None
        return bytes(cast(BufferedReader, stream).read1(_READ_CHUNK_BYTES)) or None
    ready, _, _ = select.select([stream], [], [], _POLL_INTERVAL_S)
    if not ready:
        return b""
    return os.read(stream.fileno(), _READ_CHUNK_BYTES) or None


def _deadline_error(command: str, budget: float) -> EngineExecutionError:
    return engine_failure(
        f"the engine did not answer '{command}' within {budget:g} s",
        reason="timeout",
        command=command,
        timeout_s=budget,
    )


class LenaProcess:
    """One engine process, driven one request at a time.

    Start it with :meth:`start`, which greets the engine and checks its greeting; then each
    :meth:`request` writes one request and returns the engine's answer to it. A request ends in
    :class:`EngineExecutionError` when the engine cannot be started, exits, answers with
    something that is not the protocol, stays silent past its deadline, or answers ``ok: false``
    with a code the platform has no error of its own for; in every one of those cases the
    process has been stopped, and in Docker mode its container removed, before the error is
    raised. A request the *caller* got wrong (a value JSON cannot write) raises
    ``SchemaValidationError`` and leaves the engine running.

    The process is not thread-safe: one thread talks to the engine. :meth:`close` may be called
    from a ``finally`` block on that thread, more than once, and in any state.
    """

    def __init__(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        terminate_grace_s: float,
        command_timeouts: Mapping[str, float] | None = None,
        on_progress: Callable[[Mapping[str, Any]], None] | None = None,
        on_forced_stop: Callable[[], None] | None = None,
        container_name: str | None = None,
        remove_container: Callable[[str], None] | None = None,
    ) -> None:
        """
        ``command_timeouts`` gives particular commands a wall-clock budget of their own, in
        seconds, in place of ``timeout_s``. ``on_progress`` is called with every event frame the
        engine writes while a request is being answered.

        ``container_name`` says the process is a Docker client that started the container of
        that name. ``remove_container`` is then called with that name whenever the engine did
        not end by answering ``shutdown`` and exiting, so that no container outlives its run.
        ``on_forced_stop`` is called, in either mode, after the process had to be signalled.
        """
        if not timeout_s > 0.0 or terminate_grace_s < 0.0:
            raise ValueError("timeout_s must be positive and terminate_grace_s non-negative")
        self._argv = list(argv)
        self._timeout_s = float(timeout_s)
        self._terminate_grace_s = float(terminate_grace_s)
        self._command_timeouts = dict(command_timeouts or {})
        self._on_progress = on_progress
        self._on_forced_stop = on_forced_stop
        self._container_name = container_name
        self._remove_container = remove_container
        self._process: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[bytes | _EndOfStream] = queue.Queue()
        self._readers: list[threading.Thread] = []
        self._reader_streams: list[tuple[threading.Thread, IO[bytes]]] = []
        self._releasing = threading.Event()
        self._writer: threading.Thread | None = None
        self._stderr = ""
        self._stderr_lock = threading.Lock()
        self._requests_sent = 0
        self._hello: Hello | None = None
        self._progress: list[dict[str, Any]] = []
        self._stopped = False

    def __repr__(self) -> str:
        state = "not started" if self._process is None else "running" if self.alive else "stopped"
        return f"{type(self).__name__}({self._argv[0]!r}, {state})"

    def __enter__(self) -> LenaProcess:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- what the outside may read -------------------------------------------------------------

    @property
    def argv(self) -> list[str]:
        """The command the engine was started with."""
        return list(self._argv)

    @property
    def hello(self) -> Hello | None:
        """What the engine said about itself when it was greeted."""
        return self._hello

    @property
    def alive(self) -> bool:
        """Whether the engine process is running."""
        process = self._process
        return process is not None and process.poll() is None

    @property
    def exit_code(self) -> int | None:
        """The engine's exit code once it has ended; ``None`` while it runs or if never started."""
        process = self._process
        return None if process is None else process.returncode

    @property
    def stderr(self) -> str:
        """The last ``STDERR_RING_CHARS`` characters the engine wrote on stderr."""
        with self._stderr_lock:
            return self._stderr

    @property
    def progress(self) -> list[dict[str, Any]]:
        """The event frames the engine wrote while its last request was being answered."""
        return list(self._progress)

    @property
    def requests_sent(self) -> int:
        """How many requests, ``hello`` included, have been written to the engine."""
        return self._requests_sent

    # -- the conversation ----------------------------------------------------------------------

    def start(self, *, run_id: str, seed: int) -> Hello:
        """Start the engine and greet it; return what it says about itself.

        @raises EngineUnavailableError: when the program cannot be started.
        @raises EngineExecutionError: when the engine ends or stays silent instead of greeting,
            or greets with another protocol version or another seed than this run's. In each of
            those cases the process has been stopped first.
        """
        if self._process is not None:
            raise engine_failure(
                "this engine process was already started", reason="already_started"
            )
        try:
            self._process = subprocess.Popen(
                self._argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=_POSIX,  # the engine and anything it starts are one group
            )
        except OSError as error:
            self._stopped = True
            raise engine_unavailable(
                f"the engine program '{self._argv[0]}' cannot be started: {error}",
                reason="engine_start_failed",
                argv=list(self._argv),
                cause=type(error).__name__,
            ) from error
        self._start_readers()
        try:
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

        The answer is the engine's frame with ``ok: true``; a member the engine added is passed
        on unchanged.

        @raises SchemaValidationError: when the command is not one of the nine, or the request
            holds a value JSON cannot write. The engine is left running: nothing was written.
        @raises EngineUnavailableError: in Docker mode, when the container could not be started.
        @raises EngineExecutionError: when the engine fails, breaks the protocol or stays silent;
            a ``CapabilityMismatchError``, ``ArtifactIntegrityError`` or another platform error
            when the engine answered ``ok: false`` with the code of that error. The process has
            been stopped first.
        """
        req_id = self._requests_sent + 1
        data = encode_frame(build_request(req_id, command, payload))
        process = self._require_running(command)
        budget = self._budget(command)
        try:
            answer = self._exchange(process, req_id, command, data, budget)
        except WsimError as error:
            raise self._abort(error) from error
        self._requests_sent = req_id
        return answer

    def close(self) -> int | None:
        """End the session and the process; return the engine's exit code.

        The engine is first asked to stop with ``shutdown`` and given the grace period to exit on
        its own. If it is still running after that it is terminated, killed if even that fails,
        and, in Docker mode, its container is removed by name. Safe to call more than once, and
        before the engine was started (nothing then happens and ``None`` is returned).
        """
        return self._stop(graceful=True)

    # -- internals: one request ----------------------------------------------------------------

    def _budget(self, command: str) -> float:
        return float(self._command_timeouts.get(command, self._timeout_s))

    def _require_running(self, command: str) -> subprocess.Popen[bytes]:
        if not self.alive or self._process is None:
            raise engine_failure(
                f"'{command}' cannot be sent: the engine process of this run is not running",
                reason="engine_not_running",
                command=command,
            )
        return self._process

    def _exchange(
        self,
        process: subprocess.Popen[bytes],
        req_id: int,
        command: str,
        data: bytes,
        budget: float,
    ) -> dict[str, Any]:
        """Write one request and return the answer to it, or say why there is none."""
        deadline = time.monotonic() + budget
        self._progress.clear()
        self._send(process, command, data, deadline, budget)
        while True:
            remaining = deadline - time.monotonic()
            try:
                item = self._lines.get(timeout=max(remaining, 0.0))
            except queue.Empty as error:
                raise _deadline_error(command, budget) from error
            if isinstance(item, _EndOfStream):
                if item.reason == "frame_too_large":
                    raise engine_failure(
                        f"the engine wrote more than {MAX_FRAME_BYTES} bytes without a line break"
                        f" while answering '{command}'",
                        reason="protocol_violation",
                        violation="frame_too_large",
                        command=command,
                    )
                raise self._exited(command, "before answering")
            frame = decode_frame(item)
            if is_event(frame):
                event = dict(frame)
                self._progress.append(event)
                if self._on_progress is not None:
                    self._on_progress(event)
                continue
            answer = match_answer(frame, req_id=req_id, command=command)
            if not answer["ok"]:
                raise error_from_envelope(answer, command=command)
            return answer

    def _send(
        self,
        process: subprocess.Popen[bytes],
        command: str,
        data: bytes,
        deadline: float,
        budget: float,
    ) -> None:
        """Write the request from a thread of its own, so that the deadline covers the write."""
        stdin = process.stdin
        if stdin is None:
            raise engine_failure(
                f"'{command}' cannot be sent: the engine has no input stream",
                reason="engine_not_running",
                command=command,
            )
        failures: list[BaseException] = []
        writer = threading.Thread(
            target=_write_all, args=(stdin, data, failures), name=_STDIN_THREAD, daemon=True
        )
        self._writer = writer
        writer.start()
        writer.join(timeout=max(deadline - time.monotonic(), 0.0))
        if writer.is_alive():
            # An engine that stopped reading leaves the request sitting in a full pipe.
            raise _deadline_error(command, budget)
        if failures:
            raise self._exited(command, "before answering it and closed its input")

    def _exited(self, command: str, how: str) -> EngineExecutionError:
        """The engine's stdout or stdin closed while ``command`` was outstanding."""
        process = self._process
        code: int | None = None
        if process is not None:
            try:
                code = process.wait(timeout=self._terminate_grace_s)
            except subprocess.TimeoutExpired:
                code = None
        return engine_failure(
            f"the engine exited{'' if code is None else f' with code {code}'} {how} '{command}'",
            reason="engine_exited",
            command=command,
            exit_code=code,
            stderr=self.stderr,
        )

    # -- internals: stopping -------------------------------------------------------------------

    def _abort(self, error: WsimError) -> WsimError:
        """Stop the engine if it is still running; return ``error`` with how the engine ended."""
        error = self._unstartable(error)
        if self._process is not None and not self._stopped:
            try:
                self._stop(graceful=False)
            except EngineExecutionError as cleanup_error:
                # What stopped the run is the error to report. That the engine could not be
                # cleaned up afterwards is attached to it, so that neither hides the other.
                error.add_note(f"the engine could not be cleaned up: {cleanup_error}")
                error.details["cleanup_failed"] = "container_cleanup_failed"
        error.details.setdefault("stderr", self.stderr)
        code = self.exit_code
        if code is not None:
            error.details.setdefault("exit_code", code)
        return error

    def _unstartable(self, error: WsimError) -> WsimError:
        """A container the Docker client could not start means the backend cannot be run."""
        code = error.details.get("exit_code")
        starts_only = (
            isinstance(error, EngineExecutionError)
            and not isinstance(error, EngineUnavailableError)
            and error.details.get("reason") == "engine_exited"
        )
        if not starts_only or self._container_name is None or self._hello is not None:
            return error
        if code not in _CLIENT_START_FAILURES:
            return error
        return engine_unavailable(
            f"the Docker client could not start the engine container"
            f" '{self._container_name}' (exit code {code})",
            reason="engine_start_failed",
            container=self._container_name,
            exit_code=code,
            stderr=error.details.get("stderr"),
        )

    def _stop(self, *, graceful: bool) -> int | None:
        """Stop the engine and clean up after it; return its exit code."""
        process = self._process
        if process is None:
            return None
        if self._stopped:
            return process.returncode
        self._stopped = True
        stopped_when_asked = False
        forced = False
        if process.poll() is None:
            if graceful:
                stopped_when_asked = self._ask_to_stop(process)
            if process.poll() is None:
                forced = _terminate(process, self._terminate_grace_s)
        code = process.returncode
        if code is None:
            # Bounded: a process that does not end even when killed must not hold the run.
            with contextlib.suppress(subprocess.TimeoutExpired):
                code = process.wait(timeout=self._terminate_grace_s)
        try:
            if forced and self._on_forced_stop is not None:
                self._on_forced_stop()
            remover = self._remove_container
            if not stopped_when_asked and self._container_name is not None and remover is not None:
                # The container may outlive a client that did not end by itself.
                remover(self._container_name)
        finally:
            self._release(process)
        return code

    def _ask_to_stop(self, process: subprocess.Popen[bytes]) -> bool:
        """Ask the engine to stop and let it exit on its own; say whether it did."""
        req_id = self._requests_sent + 1
        try:
            self._exchange(
                process,
                req_id,
                "shutdown",
                encode_frame(build_request(req_id, "shutdown")),
                self._terminate_grace_s,
            )
        except WsimError:
            return False  # it does not stop when asked; it is stopped below
        self._requests_sent = req_id
        with contextlib.suppress(OSError, ValueError):
            if process.stdin is not None:
                process.stdin.close()  # no more requests will come
        try:
            process.wait(timeout=self._terminate_grace_s)
        except subprocess.TimeoutExpired:
            return False
        return True

    def _release(self, process: subprocess.Popen[bytes]) -> None:
        """Close the pipes and let the reader threads end.

        A buffered stream is closed only once no thread is still reading or writing it: closing
        one under a blocked thread waits for that thread, and a thread blocked on a pipe that
        another process still holds open never returns. The reader threads poll the pipe rather
        than block on it, so they end here whenever the engine's end of the pipe is closed.
        """
        self._releasing.set()
        for thread in self._readers:
            thread.join(timeout=_READER_JOIN_S)
        for thread, stream in self._reader_streams:
            if not thread.is_alive():
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
        self._readers.clear()
        self._reader_streams.clear()
        writer = self._writer
        if writer is None or not writer.is_alive():
            with contextlib.suppress(OSError, ValueError):
                if process.stdin is not None:
                    process.stdin.close()

    # -- internals: reading --------------------------------------------------------------------

    def _start_readers(self) -> None:
        process = self._process
        assert process is not None  # called right after the process was started
        pumps: tuple[tuple[str, IO[bytes] | None, Callable[[IO[bytes]], None]], ...] = (
            (_STDOUT_THREAD, process.stdout, self._pump_stdout),
            (_STDERR_THREAD, process.stderr, self._pump_stderr),
        )
        for name, stream, pump in pumps:
            if stream is not None:
                thread = threading.Thread(target=pump, args=(stream,), name=name, daemon=True)
                thread.start()
                self._readers.append(thread)
                self._reader_streams.append((thread, stream))

    _read_chunk = staticmethod(read_chunk)

    def _pump_stdout(self, stream: IO[bytes]) -> None:
        """Hand the waiting thread every complete line the engine writes, then one end marker."""
        reason = "closed"
        pending = bytearray()
        try:
            while not self._releasing.is_set():
                chunk = self._read_chunk(stream)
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
            pass  # the pipe closed under us: that is the end of the stream as well
        finally:
            self._lines.put(_EndOfStream(reason))

    def _pump_stderr(self, stream: IO[bytes]) -> None:
        """Keep the tail of the engine's stderr, however much it writes."""
        decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        try:
            while not self._releasing.is_set():
                chunk = self._read_chunk(stream)
                if chunk is None:
                    break
                if not chunk:
                    continue
                with self._stderr_lock:
                    self._stderr = (self._stderr + decode(chunk))[-STDERR_RING_CHARS:]
        except (OSError, ValueError):
            pass


def _write_all(stdin: IO[bytes], data: bytes, failures: list[BaseException]) -> None:
    try:
        stdin.write(data)
        stdin.flush()
    except (OSError, ValueError) as error:  # the engine is gone: its end of the pipe closed
        failures.append(error)


def _terminate(process: subprocess.Popen[bytes], grace_s: float) -> bool:
    """Stop a running ``process``, escalating from a termination request to a kill.

    Returns whether a signal had to be sent, which is always the case for a process still running.
    """
    _signal(process, signal.SIGTERM)
    try:
        process.wait(timeout=grace_s)
        return True
    except subprocess.TimeoutExpired:
        _signal(process, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=grace_s)
        return True


def _signal(process: subprocess.Popen[bytes], signal_number: int) -> None:
    """Send ``signal_number`` to the engine and to anything it started."""
    try:
        if _POSIX:
            os.killpg(process.pid, signal_number)
        else:
            process.send_signal(signal_number)
    except ProcessLookupError:
        pass  # already gone
    except OSError:
        with contextlib.suppress(ProcessLookupError, OSError):
            process.send_signal(signal_number)
