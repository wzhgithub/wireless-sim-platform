"""Engine processes: starting them, the JSON-line control protocol, timeouts and clean shutdown.

The engine is a child process. In a run it is started with ``--serve`` and speaks the protocol of
``engine/src/control.hpp``: the adapter writes one JSON object per line to its stdin and the engine
answers each command with one JSON object on its stdout. Bulk results go through a file, never
through the pipe.

:class:`EngineProcess` owns that conversation. It reads the engine's stdout and stderr on its own
threads, so a command can wait with a wall-clock deadline, an engine that writes a lot of
diagnostics cannot block on a full pipe, and an engine that dies or falls silent is always
detected. Whatever goes wrong, the process is not left behind: it is asked to terminate, given a
grace period, killed, and — for a Docker container — removed.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from queue import Empty, Queue
from typing import Any

from wsim.contracts import EngineExecutionError

#: At most this many characters of the engine's stderr are reported in an error.
STDERR_EXCERPT_CHARS = 4000
#: At most this much stderr is kept while the engine runs.
_STDERR_KEEP_CHARS = 64 * 1024


class _EndOfStream:
    """Sentinel put on the stdout queue when the engine closes it."""


_END = _EndOfStream()


def excerpt(text: str) -> str:
    """The tail of `text`, short enough to put into an error message."""
    return text[-STDERR_EXCERPT_CHARS:] if len(text) > STDERR_EXCERPT_CHARS else text


def engine_error(message: str, **details: Any) -> EngineExecutionError:
    """An ``EngineExecutionError`` whose `details` carry what happened."""
    return EngineExecutionError(message, details=details)


def _cannot_start(argv: Sequence[str], error: OSError) -> EngineExecutionError:
    program = argv[0]
    if isinstance(error, FileNotFoundError):
        return engine_error(
            f"the engine program '{program}' was not found",
            reason="engine_not_found",
            argv=list(argv),
        )
    if isinstance(error, PermissionError):
        return engine_error(
            f"the engine program '{program}' is not executable",
            reason="engine_not_executable",
            argv=list(argv),
        )
    return engine_error(
        f"cannot start the engine program '{program}': {error}", reason="engine_start_failed"
    )


def _stop(process: subprocess.Popen[str], *, grace_s: float, ask_first: bool) -> bool:
    """Stop `process`, escalating from a termination request to a kill.

    With `ask_first` the process first gets `grace_s` seconds to exit on its own; otherwise it is
    asked to terminate right away (an aborted or timed-out command must not wait first). It then
    gets `grace_s` seconds to honor that request before it is killed.

    Returns True when the process had to be killed outright.
    """
    if ask_first:
        try:
            process.wait(timeout=grace_s)
            return False
        except subprocess.TimeoutExpired:
            pass
    process.terminate()
    try:
        process.wait(timeout=grace_s)
        return False
    except subprocess.TimeoutExpired:
        process.kill()
    process.wait()
    return True


def run_to_completion(
    argv: Sequence[str], *, timeout_s: float, terminate_grace_s: float
) -> tuple[int, str, str]:
    """Run a short engine command to completion; return ``(exit code, stdout, stderr)``.

    @raises EngineExecutionError: when the program cannot be started, or does not finish within
        `timeout_s` seconds (it is then terminated and, if necessary, killed).
    """
    try:
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        raise _cannot_start(argv, error) from error
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _stop(process, grace_s=terminate_grace_s, ask_first=False)
        stdout, stderr = process.communicate()
        raise engine_error(
            f"'{argv[0]}' did not finish within {timeout_s} s",
            reason="timeout",
            timeout_s=timeout_s,
            argv=list(argv),
            stderr=excerpt(stderr),
        ) from None
    return process.returncode, stdout, stderr


class EngineProcess:
    """One running engine, driven one command at a time.

    Every method that talks to the engine raises :class:`EngineExecutionError` when the engine
    cannot be started, exits, answers with something that is not the protocol, or stays silent
    past the wall-clock budget; in each of those cases the process has been stopped before the
    error is raised. A command the engine merely *refuses* (it answers ``ok: false``) raises as
    well but leaves the engine running, because the session is still healthy.
    """

    def __init__(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        terminate_grace_s: float,
        after_force_kill: Callable[[], None] | None = None,
    ) -> None:
        """
        `after_force_kill`, when given, runs after the process had to be killed outright — a
        Docker container may outlive its client and must be removed by name.
        """
        self._argv = list(argv)
        self._timeout_s = timeout_s
        self._terminate_grace_s = terminate_grace_s
        self._after_force_kill = after_force_kill
        self._process: subprocess.Popen[str] | None = None
        self._lines: Queue[str | _EndOfStream] = Queue()
        self._events: list[dict[str, Any]] = []
        self._stderr_lock = threading.Lock()
        self._stderr = ""
        self._next_id = 0
        self._threads: list[threading.Thread] = []

    @property
    def argv(self) -> list[str]:
        """The command the engine was started with."""
        return list(self._argv)

    @property
    def alive(self) -> bool:
        """Whether the engine process is running."""
        process = self._process
        return process is not None and process.poll() is None

    @property
    def stderr(self) -> str:
        """What the engine has written on stderr so far (bounded; the tail is kept)."""
        with self._stderr_lock:
            return self._stderr

    def exit_code(self, timeout_s: float = 5.0) -> int | None:
        """The engine's exit code once it has ended, or ``None`` if it is still running."""
        process = self._process
        if process is None:
            return None
        try:
            return process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return None

    def start(self) -> dict[str, Any]:
        """Start the engine and return its greeting: the ``ready`` event it writes first.

        @raises EngineExecutionError: `reason` is ``engine_not_found`` / ``engine_not_executable``
            when the program cannot be started, ``engine_exited`` when it ends before greeting,
            ``timeout`` when it stays silent, or ``protocol_violation`` when its first line is not
            a ``ready`` event.
        """
        try:
            self._process = subprocess.Popen(
                self._argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as error:
            raise _cannot_start(self._argv, error) from error
        for target in (self._pump_stdout, self._pump_stderr):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

        message = self._next_line({"command": "<greeting>"}, time.monotonic() + self._timeout_s)
        greeting = self._decode(message, {"command": "<greeting>"})
        if greeting.get("event") != "ready" or not isinstance(greeting, dict):
            self.abort()
            raise engine_error(
                "the engine did not greet with a 'ready' event",
                reason="protocol_violation",
                engine_message=greeting,
                stderr=excerpt(self.stderr),
            )
        self._events.append(greeting)
        return greeting

    def request(self, command: dict[str, Any]) -> dict[str, Any]:
        """Send `command` and return the engine's answer to it.

        The answer is the engine's JSON object with ``ok: true``. A field the engine added is
        passed through unchanged.
        """
        if not self.alive or self._process is None or self._process.stdin is None:
            raise engine_error(
                "the engine is not running",
                reason="engine_not_running",
                command=command.get("command"),
            )
        self._next_id += 1
        request_id = self._next_id
        payload = {**command, "id": request_id}
        deadline = time.monotonic() + self._timeout_s
        try:
            self._process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            self._process.stdin.flush()
            answer = self._await_answer(request_id, command, deadline)
        except (BrokenPipeError, ValueError, OSError) as error:
            # The engine closed its stdin: it is gone or going; report how it ended.
            code = self._reap()
            raise engine_error(
                f"the engine closed its input before answering '{command.get('command')}'",
                reason="engine_exited",
                command=command.get("command"),
                exit_code=code,
                stderr=excerpt(self.stderr),
                cause=str(error),
            ) from error
        except BaseException:
            # Interrupted while waiting (a timeout is raised after the engine was stopped).
            self.abort()
            raise
        return self._checked(answer, command)

    def close(self) -> int | None:
        """End the session and the process; returns the engine's exit code.

        The engine is asked to close first and given the grace period to exit on its own. If it
        is still running after that it is terminated, killed if even that fails, and — through
        the hook given at construction — its container is removed. Safe to call more than once.
        """
        process = self._process
        if process is None:
            return None
        if process.poll() is None and process.stdin is not None:
            self._next_id += 1
            try:
                process.stdin.write(json.dumps({"id": self._next_id, "command": "close"}) + "\n")
                process.stdin.flush()
                process.stdin.close()
            except (BrokenPipeError, OSError, ValueError):
                pass  # already gone: fall through to waiting for it
            self._end(ask_first=True)
        code = self._reap()
        self._join_readers()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        return code

    def abort(self) -> int | None:
        """Stop the engine now, without asking it: terminate, wait the grace period, kill.

        Returns the engine's exit code, or ``None`` if it could not be observed.
        """
        if self._process is not None:
            if self._process.poll() is None:
                self._end(ask_first=False)
            code = self._reap()
            self._join_readers()
            return code
        return None

    # -- internals -------------------------------------------------------------------------------

    def _await_answer(
        self, request_id: int, command: dict[str, Any], deadline: float
    ) -> dict[str, Any]:
        while True:
            answer = self._decode(self._next_line(command, deadline), command)
            if "event" in answer:
                self._events.append(answer)  # an asynchronous event is never an answer
                continue
            if answer.get("id") != request_id:
                self.abort()
                raise engine_error(
                    f"the engine answered command {request_id} with a message for "
                    f"{answer.get('id')!r}",
                    reason="protocol_violation",
                    command=command.get("command"),
                )
            return answer

    def _checked(self, answer: dict[str, Any], command: dict[str, Any]) -> dict[str, Any]:
        ok = answer.get("ok")
        if not isinstance(ok, bool):
            self.abort()
            raise engine_error(
                "the engine's answer has no boolean 'ok' member",
                reason="protocol_violation",
                command=command.get("command"),
                engine_message=answer,
            )
        if ok:
            return answer
        error = answer.get("error")
        error = error if isinstance(error, dict) else {}
        message = error.get("message")
        return_dict: dict[str, Any] = {
            "reason": "engine_refused",
            "command": command.get("command"),
            "engine_error_code": error.get("code"),
            "engine_details": error.get("details"),
            "stderr": excerpt(self.stderr),
        }
        raise engine_error(
            f"the engine refused '{command.get('command')}': "
            + (message if isinstance(message, str) else "(no message)"),
            **return_dict,
        )

    def _decode(self, line: str, command: dict[str, Any]) -> dict[str, Any]:
        try:
            message = json.loads(line)
        except ValueError as error:
            self.abort()
            raise engine_error(
                "the engine wrote something that is not JSON on its protocol stream",
                reason="protocol_violation",
                command=command.get("command"),
                engine_output=line[:STDERR_EXCERPT_CHARS],
                stderr=excerpt(self.stderr),
            ) from error
        if not isinstance(message, dict):
            self.abort()
            raise engine_error(
                "the engine wrote a JSON value that is not an object on its protocol stream",
                reason="protocol_violation",
                command=command.get("command"),
                engine_output=line[:STDERR_EXCERPT_CHARS],
            )
        return message

    def _next_line(self, command: dict[str, Any], deadline: float) -> str:
        while True:
            remaining = deadline - time.monotonic()
            try:
                line = self._lines.get(timeout=max(remaining, 0.0))
            except Empty:
                self.abort()
                raise engine_error(
                    f"the engine did not answer '{command.get('command')}' within "
                    f"{self._timeout_s} s",
                    reason="timeout",
                    command=command.get("command"),
                    timeout_s=self._timeout_s,
                    stderr=excerpt(self.stderr),
                ) from None
            if isinstance(line, _EndOfStream):
                code = self._reap()
                raise engine_error(
                    f"the engine exited before answering '{command.get('command')}'"
                    + (f" (exit code {code})" if code is not None else ""),
                    reason="engine_exited",
                    command=command.get("command"),
                    exit_code=code,
                    stderr=excerpt(self.stderr),
                )
            if line.strip():
                return line

    def _end(self, *, ask_first: bool) -> None:
        """Stop the engine; remove its container by name if it had to be killed outright."""
        if self._process is None:
            return
        killed = _stop(self._process, grace_s=self._terminate_grace_s, ask_first=ask_first)
        if killed and self._after_force_kill is not None:
            self._after_force_kill()

    def _reap(self) -> int | None:
        if self._process is None:
            return None
        return self.exit_code(timeout_s=self._terminate_grace_s)

    def _join_readers(self) -> None:
        for thread in self._threads:
            thread.join(timeout=1.0)
        self._threads.clear()

    def _pump_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            for line in process.stdout:
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(_END)

    def _pump_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            for line in process.stderr:
                with self._stderr_lock:
                    self._stderr = (self._stderr + line)[-_STDERR_KEEP_CHARS:]
        except (OSError, ValueError):
            pass


__all__ = ["STDERR_EXCERPT_CHARS", "EngineProcess", "engine_error", "excerpt", "run_to_completion"]
