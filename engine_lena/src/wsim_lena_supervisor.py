"""wsim-lena-supervisor: the engine service, which serves many runs at once.

The platform reaches the containerized ``ns-3 + 5G-LENA`` engine in three ways (ADR-0016). Two of
them start ``wsim-lena-runner`` for one run each and speak to it over its standard input and
output: a program on the host, or a container the gateway starts. The third is this program. It
runs beside the gateway as a service of its own, from the engine's image, with no network and
with one directory in common with the gateway: the work directory. It listens on a socket file
there, and for every run that is asked of it, it starts one runner process of that run's own — in
that run's directory, with that run's seed — and carries the lines of the request and of the
answer between the caller and that process. The runner itself is unchanged: it still serves one
run, and still takes the directory and the seed on its command line.

    wsim-lena-supervisor serve --work-dir <directory> [--runner <program>] [--max-runs <n>]

This program is also the entry point of the engine's image. Unless its first argument is
``serve``, it becomes the runner with the arguments it was given, so that a container started for
one run with the runner's arguments — the gateway's second way — runs the runner as before.

A run is addressed by the first line of its connection
-----------------------------------------------------

The socket is ``<work directory>/engine.sock``. One connection to it is one run, or a question:

    {"ping": 1}
    {"open": 1, "work_dir": "runs/<name>", "seed": 42, "timeout_s": 300}

``ping`` asks the service what it is; nothing is started, and the connection ends with the answer.
``open`` starts a run. ``work_dir`` is the run's directory, named relative to the work directory
the service was started with: the caller mounts the same directory, so what it writes there is
what the run reads. ``seed`` is the seed the runner is started with. ``timeout_s`` is how long one
request of this run may wait for its answer. The answer to ``open`` is one of::

    {"ok": true, "pid": 1234, "work_dir": "<the directory, as the service sees it>"}
    {"ok": false, "error_code": "...", "message": "...", "details": {...}}

After ``ok: true`` every line the caller writes is a request to the runner and every line the
runner writes is written back, unchanged: the nine commands of the control protocol, as
``wsim/engine_lena/protocol.py`` defines them, with the events the runner writes between a
request and its answer.

How a run ends
--------------

* The caller closes the connection, after ``shutdown`` or without it. The runner's input is
  closed, and it is given a grace period to exit; then it is terminated and, if need be, killed.
* A request waits longer than ``timeout_s`` for its answer. The runner is ended, the caller is
  sent ``{"req_id": N, "ok": false, "error_code": "ENGINE_TIMEOUT", ...}`` for that request, and
  the connection is closed.
* The runner exits with a request unanswered. The caller is sent an error envelope for that
  request with the runner's exit code and the end of what it wrote on stderr, and the connection
  is closed.

Each of these ends one run and no other: every run has a process, a directory, a seed and a
connection of its own, and nothing is shared between them but the service. This program uses only
the Python standard library, because the engine's image holds nothing else.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import hashlib
import json
import math
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

#: The version of the service's own protocol, which ``ping`` and ``open`` carry.
PROTOCOL_VERSION = 1

#: What the service calls itself in its answer to ``ping``.
SERVICE_ID = "wsim-lena-supervisor"

#: The socket file, in the work directory.
SOCKET_NAME = "engine.sock"

#: Where the engine's image keeps the runner.
DEFAULT_RUNNER = "/usr/local/bin/wsim-lena-runner"

#: Runs served at once unless the service is told otherwise. It is the most jobs one gateway
#: runs at once, so the gateway's own limit on jobs is what binds before this one does.
DEFAULT_MAX_RUNS = 32

#: How long one request may wait for its answer, unless the run says otherwise.
DEFAULT_TIMEOUT_S = 300.0

#: How long a connection may wait for its first line to arrive.
HANDSHAKE_TIMEOUT_S = 60.0

#: How long the service may wait for the caller to take what it writes back.
WRITE_TIMEOUT_S = 60.0

#: How long a runner is given to exit when it is asked to, before it is terminated.
TERMINATE_GRACE_S = 3.0

#: A seed reaches the runner as a 64-bit unsigned integer.
SEED_HIGHEST = 2**64 - 1

#: The most one frame may occupy, as in the control protocol of the platform.
MAX_FRAME_BYTES = 64 * 1024 * 1024

#: The most of the runner's stderr that is kept, and reported when the run fails.
STDERR_RING_CHARS = 64 * 1024

_POLL_S = 0.1
_READ_CHUNK_BYTES = 64 * 1024
_EXIT_WAIT_S = 5.0
_POSIX = os.name == "posix"

_CLIENT_CLOSED = "client_closed"
_RUNNER_EXITED = "runner_exited"
_PROTOCOL_VIOLATION = "protocol_violation"
_STOPPED = "stopped"

_USAGE = (
    "usage: wsim-lena-supervisor serve --work-dir <directory>"
    " [--runner <program>] [--max-runs <n>] [--terminate-grace-s <seconds>]\n"
    "       wsim-lena-supervisor <the runner's arguments>   (it becomes the runner)\n"
)


def log(message: str) -> None:
    """Write one line about what the service is doing to its standard error."""
    stamp = datetime.now(UTC).isoformat(timespec="milliseconds")
    sys.stderr.write(f"{stamp} {SERVICE_ID}: {message}\n")
    sys.stderr.flush()


def encode(message: dict[str, Any]) -> bytes:
    """``message`` as one line of JSON, the form every frame takes on the socket."""
    return json.dumps(message, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"


def refusal(error_code: str, message: str, **details: Any) -> dict[str, Any]:
    """An answer that refuses what was asked, in the shape of the protocol's error envelope."""
    return {"ok": False, "error_code": error_code, "message": message, "details": details}


def sha256_of_file(path: str) -> str | None:
    """The SHA-256 of the file at ``path``, or ``None`` when it cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(1 << 16):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _readable(stream: socket.socket | IO[bytes]) -> bool:
    """Whether ``stream`` has something to read now, or has ended."""
    try:
        ready, _, _ = select.select([stream], [], [], _POLL_S)
    except (OSError, ValueError):
        return True  # it is closed: the read below says so
    return bool(ready)


def _read(stream: socket.socket | IO[bytes]) -> bytes | None:
    """What ``stream`` has written: ``b""`` when nothing yet, ``None`` once it has ended.

    The wait is short and repeated, so that a thread reading here never sits in a read it cannot
    leave.
    """
    if not _readable(stream):
        return b""
    try:
        return os.read(stream.fileno(), _READ_CHUNK_BYTES) or None
    except (OSError, ValueError):
        return None


def _line(pending: bytearray) -> bytes | None:
    """The first complete line of ``pending``, removed from it; ``None`` when there is none."""
    end = pending.find(b"\n")
    if end < 0:
        return None
    line = bytes(pending[:end])
    del pending[: end + 1]
    return line


def first_line(connection: socket.socket) -> bytes | None:
    """The first line a new connection writes, within the handshake's time; ``None`` if none."""
    deadline = time.monotonic() + HANDSHAKE_TIMEOUT_S
    pending = bytearray()
    while (remaining := deadline - time.monotonic()) > 0.0:
        connection.settimeout(remaining)
        try:
            chunk = connection.recv(_READ_CHUNK_BYTES)
        except OSError:
            return None
        if not chunk:
            return None
        pending += chunk
        line = _line(pending)
        if line is not None:
            return line
        if len(pending) > MAX_FRAME_BYTES:
            return None
    return None


class _Refused(Exception):
    """What was asked of the service cannot be done; the caller is told why."""

    def __init__(self, error_code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = details


def _request_of(line: bytes) -> tuple[int | None, str]:
    """The ``req_id`` and ``cmd`` of a protocol frame, or ``(None, "")`` when it carries neither."""
    try:
        frame = json.loads(line)
    except ValueError:
        return None, ""
    if not isinstance(frame, dict):
        return None, ""
    request_id = frame.get("req_id")
    command = frame.get("cmd")
    if isinstance(request_id, bool) or not isinstance(request_id, int):
        return None, ""
    return request_id, command if isinstance(command, str) else ""


class Run:
    """One run: the caller's connection, the runner process of the run, and what joins them."""

    def __init__(
        self,
        service: Supervisor,
        connection: socket.socket,
        directory: Path,
        seed: int,
        timeout_s: float,
    ) -> None:
        self._service = service
        self._connection = connection
        self._directory = directory
        self._seed = seed
        self._timeout_s = timeout_s
        self._process: subprocess.Popen[bytes] | None = None
        self._state = threading.Lock()
        self._ended = False
        self._opened = time.monotonic()
        self._outstanding: tuple[int, str] | None = None
        self._timer: threading.Timer | None = None
        self._deadline_hit = False
        self._stderr = ""
        self._stderr_lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def __repr__(self) -> str:
        ended = "ended" if self._ended else "live"
        return f"{type(self).__name__}({str(self._directory)!r}, seed={self._seed}, {ended})"

    @property
    def pid(self) -> int:
        """The id of the runner process, which is what the caller is told when the run opens."""
        assert self._process is not None  # start() comes first
        return self._process.pid

    @property
    def directory(self) -> Path:
        """The run's directory, as the service sees it."""
        return self._directory

    @property
    def seed(self) -> int:
        """The seed the runner was started with."""
        return self._seed

    @property
    def ended(self) -> bool:
        """Whether the run has ended."""
        return self._ended

    @property
    def live_seconds(self) -> float:
        """How long the run has been served: until it ended, or until now."""
        return time.monotonic() - self._opened

    @property
    def stderr(self) -> str:
        """The end of what the runner wrote on stderr."""
        with self._stderr_lock:
            return self._stderr

    def start(self) -> None:
        """Start the runner of this run, in its directory and with its seed.

        @raises OSError: when the runner cannot be started.
        """
        self._process = subprocess.Popen(
            [
                self._service.runner,
                "--serve",
                "--work-dir",
                str(self._directory),
                "--seed",
                str(self._seed),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=_POSIX,  # the runner and anything it starts are one group
        )

    def serve(self) -> None:
        """Carry lines between the caller and the runner until the run ends."""
        assert self._process is not None  # start() comes first
        for name, pump in (
            ("wsim-lena-requests", self._pump_requests),
            ("wsim-lena-answers", self._pump_answers),
            ("wsim-lena-stderr", self._pump_stderr),
        ):
            thread = threading.Thread(target=pump, name=name, daemon=True)
            self._threads.append(thread)
            thread.start()

    def finish(self, reason: str) -> None:
        """End the run: stop its runner and close its connection.

        ``reason`` is ``client_closed`` when the caller went away, ``runner_exited`` when the
        runner did, ``protocol_violation`` when the runner broke the framing of its answers, or
        ``stopped`` when the service itself stops. A request the caller is still waiting for is
        answered first, as far as it can be.
        """
        with self._state:
            if self._ended:
                return
            self._ended = True
        owed, self._outstanding = self._outstanding, None
        self._cancel_timer()
        process = self._process
        if process is None:
            return
        if owed is not None and reason in (_RUNNER_EXITED, _PROTOCOL_VIOLATION):
            # What the engine wrote on stderr is reported with its exit, and the last of it
            # may still be on its way: the thread that keeps it is given a moment to catch up.
            code = self._exit_code(process)
            stderr_thread = self._threads[2] if len(self._threads) > 2 else None
            if stderr_thread is not None and stderr_thread is not threading.current_thread():
                stderr_thread.join(timeout=_EXIT_WAIT_S)
            self._owe(owed, reason, code)
        self._stop(process)
        with contextlib.suppress(OSError):
            self._connection.shutdown(socket.SHUT_RDWR)
        current = threading.current_thread()
        for thread in self._threads:
            if thread is not current and thread.is_alive():
                thread.join(timeout=_EXIT_WAIT_S)
        with contextlib.suppress(OSError):
            self._connection.close()
        self._close_streams(process, current)
        self._service._forgotten(self, reason)

    # -- between the caller and the runner ------------------------------------------------------

    def _pump_requests(self) -> None:
        """Write every line the caller sends to the runner; notice when the caller goes away."""
        assert self._process is not None
        pending = bytearray()
        while not self._ended:
            if not _readable(self._connection):
                continue
            try:
                chunk = self._connection.recv(_READ_CHUNK_BYTES)
            except OSError:
                chunk = None
            if not chunk:
                self.finish(_CLIENT_CLOSED)
                return
            pending += chunk
            while (line := _line(pending)) is not None:
                try:
                    self._forward(line)
                except OSError:
                    return  # the runner's input closed: its exit is reported by _pump_answers
            if len(pending) > MAX_FRAME_BYTES:
                self.finish(_PROTOCOL_VIOLATION)
                return

    def _forward(self, line: bytes) -> None:
        """Give the runner one request, with the run's deadline armed over it."""
        request_id, command = _request_of(line)
        self._arm(request_id, command)
        assert self._process is not None
        stdin = self._process.stdin
        if stdin is None:
            return
        data = line + b"\n"
        written = 0
        while written < len(data):
            written += os.write(stdin.fileno(), data[written:])

    def _pump_answers(self) -> None:
        """Write every line the runner writes back to the caller; notice when the runner exits."""
        assert self._process is not None
        process = self._process
        pending = bytearray()
        violation = False
        while not self._ended:
            chunk = _read(process.stdout)  # type: ignore[arg-type]
            if chunk is None:
                break
            if not chunk:
                continue
            pending += chunk
            while (line := _line(pending)) is not None:
                self._answer(line)
            if len(pending) > MAX_FRAME_BYTES:
                violation = True
                break
        self.finish(_PROTOCOL_VIOLATION if violation else _RUNNER_EXITED)

    def _answer(self, line: bytes) -> None:
        """Give the caller one line the runner wrote; the deadline ends if it is an answer."""
        request_id, _ = _request_of(line)
        if self._outstanding is not None and request_id == self._outstanding[0]:
            self._outstanding = None
            self._cancel_timer()
        try:
            self._connection.sendall(line + b"\n")
        except OSError:
            self.finish(_CLIENT_CLOSED)

    def _pump_stderr(self) -> None:
        """Keep the end of what the runner writes on stderr."""
        assert self._process is not None
        decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        while not self._ended:
            chunk = _read(self._process.stderr)  # type: ignore[arg-type]
            if chunk is None:
                return
            if not chunk:
                continue
            with self._stderr_lock:
                self._stderr = (self._stderr + decode(chunk))[-STDERR_RING_CHARS:]

    # -- the deadline ---------------------------------------------------------------------------

    def _arm(self, request_id: int | None, command: str) -> None:
        """The run ends if request ``request_id`` is not answered within its time."""
        self._outstanding = (request_id, command) if request_id is not None else None
        if request_id is None:
            return
        timer = threading.Timer(self._timeout_s, self._on_deadline)
        timer.daemon = True
        with self._state:
            self._timer = timer
        timer.start()

    def _cancel_timer(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()

    def _on_deadline(self) -> None:
        """A request was not answered in time: the runner is ended and the caller is told."""
        timer = threading.current_thread()
        with self._state:
            if self._ended or self._timer is not timer:
                return  # it was answered, or another request is the one outstanding now
            self._deadline_hit = True
            self._timer = None
        assert self._process is not None
        process = self._process
        log(
            f"run {process.pid}: a request waited {self._timeout_s:g} s for its answer;"
            " the run is ended"
        )
        self._kill(process)

    def _owe(self, owed: tuple[int, str], reason: str, code: int | None) -> None:
        """Tell the caller why the request it is waiting for will have no answer."""
        request_id, command = owed
        if self._deadline_hit:
            answer = refusal(
                "ENGINE_TIMEOUT",
                f"the engine did not answer '{command}' within {self._timeout_s:g} s:"
                " the engine service ended the run",
                reason="timeout",
                command=command,
                timeout_s=self._timeout_s,
            )
        elif reason == _PROTOCOL_VIOLATION:
            answer = refusal(
                "ENGINE_EXECUTION_ERROR",
                f"the engine wrote more than {MAX_FRAME_BYTES} bytes without a line break while"
                f" answering '{command}'",
                reason="protocol_violation",
                violation="frame_too_large",
                command=command,
            )
        else:
            answer = refusal(
                "ENGINE_EXECUTION_ERROR",
                f"the engine exited with code {code} while answering '{command}'",
                reason="engine_exited",
                command=command,
                exit_code=code,
                stderr=self.stderr,
            )
        with contextlib.suppress(OSError):
            self._connection.sendall(encode({"req_id": request_id, **answer}))

    # -- ending ---------------------------------------------------------------------------------

    def _exit_code(self, process: subprocess.Popen[bytes]) -> int | None:
        """The runner's exit code, once its output has ended: it is about to exit, or has."""
        try:
            return process.wait(timeout=_EXIT_WAIT_S)
        except subprocess.TimeoutExpired:
            return None

    def _stop(self, process: subprocess.Popen[bytes]) -> None:
        """Stop the runner. One that can end by itself is asked to first."""
        if process.poll() is not None:
            return
        if self._threads and threading.current_thread() is self._threads[0]:
            # This is the thread that writes to the runner's input, and the only one that may
            # close it: the runner ends by itself once its input has ended.
            with contextlib.suppress(OSError, ValueError):
                if process.stdin is not None:
                    process.stdin.close()
            try:
                process.wait(timeout=self._service.grace_s)
                return
            except subprocess.TimeoutExpired:
                pass
        self._kill(process)

    def _kill(self, process: subprocess.Popen[bytes]) -> None:
        """End the runner, escalating from a termination request to a kill."""
        self._signal(process, signal.SIGTERM)
        try:
            process.wait(timeout=self._service.grace_s)
            return
        except subprocess.TimeoutExpired:
            pass
        self._signal(process, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_EXIT_WAIT_S)

    @staticmethod
    def _signal(process: subprocess.Popen[bytes], number: int) -> None:
        """Send ``number`` to the runner and to anything it started."""
        try:
            if _POSIX:
                os.killpg(process.pid, number)
            else:
                process.send_signal(number)
        except (ProcessLookupError, PermissionError, OSError):
            pass  # already gone

    def _close_streams(self, process: subprocess.Popen[bytes], current: threading.Thread) -> None:
        """Close the pipes, each once no thread reads or writes it any more.

        A buffered stream is closed only when its thread has ended, or when this is its thread:
        closing one under a blocked thread waits for that thread, and a thread blocked on a pipe
        that another process still holds open never returns.
        """
        for index, stream in enumerate((process.stdin, process.stdout, process.stderr)):
            if stream is None:
                continue
            thread = self._threads[index] if index < len(self._threads) else None
            if thread is None or thread is current or not thread.is_alive():
                with contextlib.suppress(OSError, ValueError):
                    stream.close()


class Supervisor:
    """The engine service over one work directory: its socket, and the runs it serves."""

    def __init__(
        self,
        work_dir: Path,
        *,
        runner: str = DEFAULT_RUNNER,
        max_runs: int = DEFAULT_MAX_RUNS,
        grace_s: float = TERMINATE_GRACE_S,
    ) -> None:
        if max_runs < 1 or not math.isfinite(grace_s) or grace_s < 0.0:
            raise ValueError("max_runs must be at least 1 and terminate_grace_s non-negative")
        self._work_dir = Path(work_dir)
        self._runner = runner
        self._max_runs = max_runs
        self._grace_s = float(grace_s)
        self._runs: set[Run] = set()
        self._lock = threading.Lock()
        self._listener: socket.socket | None = None
        self._stopping = threading.Event()
        self._runner_sha256: str | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._work_dir)!r}, runner={self._runner!r})"

    @property
    def work_dir(self) -> Path:
        """The directory the service serves, which the caller mounts as well."""
        return self._work_dir

    @property
    def runner(self) -> str:
        """The engine program each run is started from."""
        return self._runner

    @property
    def grace_s(self) -> float:
        """How long a runner is given to exit when it is asked to."""
        return self._grace_s

    @property
    def socket_path(self) -> Path:
        """The socket file the service listens on."""
        return self._work_dir / SOCKET_NAME

    @property
    def max_runs(self) -> int:
        """How many runs the service serves at once."""
        return self._max_runs

    @property
    def live_runs(self) -> int:
        """How many runs are being served right now."""
        with self._lock:
            return len(self._runs)

    @property
    def runner_sha256(self) -> str | None:
        """The SHA-256 of the engine program, which identifies the engine build; ``None`` when
        the program cannot be read."""
        return self._runner_sha256

    def listen(self) -> None:
        """Bind the socket of the work directory.

        @raises RuntimeError: when another engine service already serves this directory.
        @raises OSError: when the socket cannot be created.
        """
        self._work_dir.mkdir(parents=True, exist_ok=True)
        path = self.socket_path
        if path.exists():
            if self._served_elsewhere(path):
                raise RuntimeError(f"another {SERVICE_ID} already serves '{self._work_dir}'")
            path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(path))
            listener.listen(64)
        except OSError:
            listener.close()
            raise
        listener.settimeout(_POLL_S)
        self._listener = listener
        self._runner_sha256 = sha256_of_file(self._runner)

    @staticmethod
    def _served_elsewhere(path: Path) -> bool:
        """Whether something still answers on the socket file at ``path``."""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(1.0)
                probe.connect(str(path))
        except OSError:
            return False
        return True

    def serve(self) -> None:
        """Answer every connection until :meth:`stop` is called; then end every run."""
        listener = self._listener
        assert listener is not None  # listen() comes first
        try:
            while not self._stopping.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                except OSError:
                    if self._stopping.is_set():
                        break
                    raise
                threading.Thread(
                    target=self._attend, args=(connection,), daemon=True, name="wsim-lena-session"
                ).start()
        finally:
            self._shutdown(listener)

    def stop(self) -> None:
        """Ask :meth:`serve` to return; safe to call from a handler of a signal."""
        self._stopping.set()

    def _shutdown(self, listener: socket.socket) -> None:
        """End every run, close the socket and remove its file."""
        with self._lock:
            runs = list(self._runs)
        for run in runs:
            run.finish(_STOPPED)
        with contextlib.suppress(OSError):
            listener.close()
        with contextlib.suppress(OSError):
            self.socket_path.unlink()

    # -- one connection -------------------------------------------------------------------------

    def _attend(self, connection: socket.socket) -> None:
        """Read the first line of a connection: a question, or the start of a run."""
        run: Run | None = None
        try:
            line = first_line(connection)
            if line is None:
                return  # nothing was asked, or the caller went away
            try:
                request = json.loads(line)
            except ValueError as error:
                raise _Refused(
                    "SCHEMA_VALIDATION_ERROR", "a connection opens with one JSON object"
                ) from error
            if not isinstance(request, dict):
                raise _Refused("SCHEMA_VALIDATION_ERROR", "a connection opens with one JSON object")
            if request.get("ping") == PROTOCOL_VERSION:
                self._answer_ping(connection)
                with contextlib.suppress(OSError):
                    connection.close()
                return
            if request.get("open") != PROTOCOL_VERSION:
                raise _Refused(
                    "SCHEMA_VALIDATION_ERROR",
                    "the first line of a connection is a ping or an open, and names its version",
                    expected=PROTOCOL_VERSION,
                    found=request.get("open", request.get("ping")),
                )
            directory, seed, timeout_s = self._checked(request)
            run = self._start(connection, directory, seed, timeout_s)
        except _Refused as refused:
            with contextlib.suppress(OSError):
                connection.sendall(
                    encode(refusal(refused.error_code, refused.message, **refused.details))
                )
        except OSError:
            pass  # the caller went away while its run was being opened
        if run is None:
            with contextlib.suppress(OSError):
                connection.close()
            return
        try:
            connection.settimeout(WRITE_TIMEOUT_S)
            connection.sendall(encode({"ok": True, "pid": run.pid, "work_dir": str(run.directory)}))
        except OSError:
            run.finish(_CLIENT_CLOSED)
            return
        log(f"run {run.pid} opened in '{run.directory}' with seed {run.seed}")
        run.serve()

    def _start(
        self, connection: socket.socket, directory: Path, seed: int, timeout_s: float
    ) -> Run:
        """Start the runner of a run, unless the service serves as many runs as it may."""
        with self._lock:
            if len(self._runs) >= self._max_runs:
                raise _Refused(
                    "ENGINE_UNAVAILABLE",
                    f"the engine service serves at most {self._max_runs} runs at once",
                    reason="too_many_runs",
                    max_runs=self._max_runs,
                    live_runs=len(self._runs),
                )
            run = Run(self, connection, directory, seed, timeout_s)
            try:
                run.start()
            except OSError as error:
                raise _Refused(
                    "ENGINE_UNAVAILABLE",
                    f"the engine program '{self._runner}' cannot be started: {error}",
                    reason="engine_start_failed",
                    runner=self._runner,
                ) from error
            self._runs.add(run)
        return run

    def _checked(self, request: dict[str, Any]) -> tuple[Path, int, float]:
        """The directory, the seed and the request time of the run ``request`` opens."""
        named = request.get("work_dir")
        if not isinstance(named, str) or not named:
            raise _Refused(
                "SCHEMA_VALIDATION_ERROR", "a run is opened with its directory in 'work_dir'"
            )
        relative = Path(named)
        if relative.is_absolute() or ".." in relative.parts:
            raise _Refused(
                "SCHEMA_VALIDATION_ERROR",
                "a run's directory is named relative to the work directory, without '..'",
                work_dir=named,
            )
        root = self._work_dir.resolve()
        directory = (self._work_dir / relative).resolve()
        if directory == root or not directory.is_relative_to(root):
            raise _Refused(
                "SCHEMA_VALIDATION_ERROR",
                "a run's directory is inside the work directory the engine service serves",
                work_dir=named,
                work_directory=str(root),
            )
        if not directory.is_dir():
            raise _Refused(
                "SCHEMA_VALIDATION_ERROR",
                f"the run's directory '{named}' is not a directory of the work directory",
                work_dir=named,
            )
        seed = request.get("seed")
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= SEED_HIGHEST:
            raise _Refused(
                "SCHEMA_VALIDATION_ERROR",
                f"a run is opened with its seed, an integer from 0 to {SEED_HIGHEST}, in 'seed'",
                seed=seed,
            )
        timeout_s = request.get("timeout_s", DEFAULT_TIMEOUT_S)
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s <= 0.0
        ):
            raise _Refused(
                "SCHEMA_VALIDATION_ERROR",
                "a run's 'timeout_s' is a positive number of seconds",
                timeout_s=timeout_s,
            )
        return directory, seed, float(timeout_s)

    def _answer_ping(self, connection: socket.socket) -> None:
        """Say what the service is; nothing is started."""
        answer = {
            "ok": True,
            "service": SERVICE_ID,
            "protocol_version": PROTOCOL_VERSION,
            "runner": self._runner,
            "runner_sha256": self._runner_sha256,
            "live_runs": self.live_runs,
            "max_runs": self._max_runs,
        }
        with contextlib.suppress(OSError):
            connection.settimeout(WRITE_TIMEOUT_S)
            connection.sendall(encode(answer))

    def _forgotten(self, run: Run, reason: str) -> None:
        """A run has ended: it no longer counts, and the service's log says so."""
        with self._lock:
            self._runs.discard(run)
        log(f"run {run.pid} ended ({reason}) after {run.live_seconds:.3f} s")


def _serve(arguments: list[str]) -> int:
    """``serve``: answer runs until the service is stopped."""
    parser = argparse.ArgumentParser(
        prog="wsim-lena-supervisor",
        description="Serve runs of the ns-3 + 5G-LENA engine over a socket in a work directory.",
    )
    parser.add_argument(
        "--work-dir", required=True, help="The directory the caller mounts as well."
    )
    parser.add_argument(
        "--runner", default=DEFAULT_RUNNER, help="The engine program each run is started from."
    )
    parser.add_argument(
        "--max-runs",
        type=int,
        default=DEFAULT_MAX_RUNS,
        help="Runs served at once (default: %(default)s).",
    )
    parser.add_argument(
        "--terminate-grace-s",
        type=float,
        default=TERMINATE_GRACE_S,
        help="Seconds a runner is given to exit when asked, before it is terminated.",
    )
    options = parser.parse_args(arguments)
    try:
        supervisor = Supervisor(
            Path(options.work_dir),
            runner=options.runner,
            max_runs=options.max_runs,
            grace_s=options.terminate_grace_s,
        )
        supervisor.listen()
    except (RuntimeError, OSError, ValueError) as error:
        log(f"cannot serve '{options.work_dir}': {error}")
        return 1
    log(
        f"serving '{supervisor.work_dir}' on '{supervisor.socket_path}'; runner"
        f" '{supervisor.runner}'; at most {supervisor.max_runs} runs at once"
    )
    for number in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(ValueError, OSError):
            signal.signal(number, lambda *_: supervisor.stop())
    supervisor.serve()
    log("stopped")
    return 0


def _become_runner(arguments: list[str]) -> int:
    """Become the runner with the arguments given: the image's other way of being started."""
    try:
        os.execv(DEFAULT_RUNNER, [DEFAULT_RUNNER, *arguments])
    except OSError as error:
        sys.stderr.write(f"wsim-lena-supervisor: cannot start '{DEFAULT_RUNNER}': {error}\n")
    return 127


def main(argv: list[str]) -> int:
    """The program: the service with ``serve``, the runner with any other arguments."""
    if argv and argv[0] == "serve":
        return _serve(argv[1:])
    if argv and argv[0] in ("-h", "--help"):
        sys.stdout.write(_USAGE)
        return 0
    return _become_runner(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
