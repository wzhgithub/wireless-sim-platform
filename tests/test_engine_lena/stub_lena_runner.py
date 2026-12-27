"""``StubLenaProcess``: a stand-in for ``wsim-lena-runner`` that speaks the real protocol.

The stub is the other end of the control protocol in these tests. It is started as a real
executable, reads the same NDJSON requests from stdin, finds its inputs under ``in/`` of the
work directory, writes the same files to ``out/`` and answers on stdout. It uses only the
standard library so that it starts quickly.

A fault file is a JSON list of rules. Each rule names the command it applies to (``on``, or
``*``) and an ``action``:

* before the command runs: ``malformed_json``, ``non_utf8``, ``json_array`` (answer with
  something that is not a protocol frame), ``refuse`` (answer an error envelope), ``crash`` (end
  the process), ``hang`` (never answer), ``silent`` (read the next request without answering
  this one), ``raw_frame`` (write a frame exactly as the rule's ``text`` gives it, with
  ``{req_id}`` replaced by the request's number), ``wait_for_file`` (hold the answer until the
  file at ``path`` exists, for at most ``timeout_s``, so that a test can keep one run busy
  while another is served beside it);
* after the command ran, changing its answer (``after: true``): ``wrong_req_id``, ``no_ok``,
  ``override`` (merge ``fields`` into the answer), ``unfold_member`` (put the members of the
  answer's member ``member`` into the answer in its place: the form the runner had before its
  repair, when it answered ``capability`` with the manifest itself), ``tamper_output`` (append to
  a published file), ``symlink_output`` (replace a file in ``out/`` by a symbolic link to
  ``target``), and ``raw_frame``, which then stands in place of the answer;
* while the ``checkpoint`` command runs: ``raw_checkpoint`` (write ``text`` as the checkpoint and
  declare ``sim_time_s`` and the digest of what was written).

The stub emulates the two bind mounts of Docker mode: a request that names ``/work/in/...`` or
``/work/out/...`` is read from and written to the same place inside the work directory it was
given, which on the host is the run directory.

Runs served at once by the engine service share the environment of the service, so one faults file
and one outputs directory would fault and publish for all of them alike. ``WSIM_STUB_RUN_SETTINGS``
names a directory in which a run has settings of its own, by its seed: ``<directory>/<seed>/``
``faults.json`` and ``outputs/`` stand in for the shared ones where they exist.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2.0"
ENGINE_ID = "ns3-5g-lena"
LENA_VERSION = "v5.4-stub"
NS3_VERSION = "ns-3.49-stub"
CHECKPOINT_FORMAT = "wsim-lena-checkpoint/1"

CONTAINER_IN = "/work/in"
CONTAINER_OUT = "/work/out"

COMMANDS = (
    "hello",
    "capability",
    "prepare",
    "step_until",
    "snapshot",
    "apply_knob",
    "checkpoint",
    "collect",
    "shutdown",
)

#: What ``collect`` publishes, by file name, and the member of its answer that names it.
OUTPUTS: tuple[tuple[str, str], ...] = (
    ("summary.json", "summary_path"),
    ("packet_trace.parquet", "packet_trace_path"),
    ("event_trace.parquet", "event_trace_path"),
    ("prb_trace.parquet", "prb_trace_path"),
)

#: Environment variables that configure one stub process.
ENV_LOG = "WSIM_STUB_LOG"
ENV_FAULTS = "WSIM_STUB_FAULTS"
ENV_OUTPUTS = "WSIM_STUB_OUTPUTS"
ENV_MANIFEST = "WSIM_STUB_MANIFEST"
#: Where the directory given with ``--work-dir`` appears to the engine, when a client mounts it.
ENV_REPORT_WORK_DIR = "WSIM_STUB_REPORT_WORK_DIR"
#: Where the settings of one run are, by its seed; see the module docstring.
ENV_RUN_SETTINGS = "WSIM_STUB_RUN_SETTINGS"

#: What a fault that runs before the command decides.
_ANSWER_NORMALLY = 0
_STAY_SILENT = 1


class Refused(Exception):
    """The request cannot be served; answer with an error envelope."""

    def __init__(self, error_code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = details


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 16):
            digest.update(chunk)
    return digest.hexdigest()


def _write_bytes(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _write(frame: Mapping[str, Any]) -> None:
    _write_bytes(json.dumps(frame, separators=(",", ":"), sort_keys=True).encode("utf-8") + b"\n")


def _log(event: Mapping[str, Any]) -> None:
    location = os.environ.get(ENV_LOG)
    if not location:
        return
    line = json.dumps({"pid": os.getpid(), **event}, separators=(",", ":"), sort_keys=True)
    with open(location, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _faults(command: str) -> list[dict[str, Any]]:
    location = os.environ.get(ENV_FAULTS)
    if not location:
        return []
    rules = json.loads(Path(location).read_text(encoding="utf-8"))
    assert isinstance(rules, list)
    return [rule for rule in rules if rule.get("on", "*") in (command, "*")]


class Engine:
    """The stateful side of the stub: what a prepared run remembers between commands."""

    def __init__(self, work_dir: Path, seed: int) -> None:
        self.work_dir = work_dir
        settings = os.environ.get(ENV_RUN_SETTINGS)
        #: This run's own settings, by its seed, when the test gives it any.
        self.settings = Path(settings) / str(seed) if settings else None
        # The directory the engine reports its files under. A container's engine sees the run
        # directory at /work while the client that started it reads the host directory.
        self.reported_dir = Path(os.environ.get(ENV_REPORT_WORK_DIR) or work_dir)
        self.seed = seed
        self.manifest: dict[str, Any] = self._manifest()
        self.plan_digest = ""
        self.duration_s = 0.0
        self.node_ids: list[str] = []
        self.now = 0.0
        self.handovers = 0
        self.commits: list[dict[str, Any]] = []
        self.prepared = False

    @staticmethod
    def _manifest() -> dict[str, Any]:
        location = os.environ.get(ENV_MANIFEST, "")
        document = json.loads(Path(location).read_text(encoding="utf-8"))
        assert isinstance(document, dict)
        return document

    # -- where the engine's files are ---------------------------------------------------------

    def host_path(self, reported: str) -> Path:
        """Where a path the request names lives on this host (the emulated mount table)."""
        for container_dir, host_name in ((CONTAINER_IN, "in"), (CONTAINER_OUT, "out")):
            if reported == container_dir:
                return self.work_dir / host_name
            if reported.startswith(container_dir + "/"):
                return self.work_dir / host_name / reported[len(container_dir) + 1 :]
        return Path(reported)

    def engine_path(self, host: Path) -> str:
        """A file of the run directory as this engine reports it.

        The engine reports paths under the work directory it was given: ``/work`` when it runs
        in the container, a host directory when it is started directly.
        """
        try:
            inside = host.resolve().relative_to(self.work_dir.resolve())
        except ValueError:
            return str(host)  # not a file of the run directory
        return str(self.reported_dir / inside)

    def faults(self, command: str) -> list[dict[str, Any]]:
        """The fault rules that apply to ``command`` in this run."""
        if self.settings is None:
            return _faults(command)
        own = self.settings / "faults.json"
        if not own.is_file():
            return []  # a run with no faults of its own is a healthy engine
        rules = json.loads(own.read_text(encoding="utf-8"))
        assert isinstance(rules, list)
        return [rule for rule in rules if rule.get("on", "*") in (command, "*")]

    def outputs(self) -> Path:
        """The directory this run publishes its files from."""
        if self.settings is not None and (self.settings / "outputs").is_dir():
            return self.settings / "outputs"
        return Path(os.environ.get(ENV_OUTPUTS, "."))

    # -- the nine commands ---------------------------------------------------------------------

    def hello(self, request: dict[str, Any]) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "engine_id": ENGINE_ID,
            "lena_version": LENA_VERSION,
            "ns3_version": NS3_VERSION,
            "capability_api": self.manifest["engine_capability_api"],
            "image_digest": "sha256:" + sha256_of(Path(__file__).resolve()),
            "seed": self.seed,
        }

    def capability(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"manifest": self.manifest}

    def prepare(self, request: dict[str, Any]) -> dict[str, Any]:
        plan_path = self.host_path(str(request.get("build_plan_path", "")))
        if not plan_path.is_file():
            raise Refused(
                "ENGINE_PREPARE_FAILED",
                "the BuildPlan was not mounted",
                build_plan_path=request.get("build_plan_path"),
            )
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        scenario = plan["expanded_scenario"]
        self.plan_digest = plan["build_plan_digest"]
        self.duration_s = float(scenario["duration_s"])
        self.node_ids = sorted(scenario["nodes"])

        ir_manifest = request.get("ir_manifest") or {}
        for entry in ir_manifest.get("ir", []):
            artifact = self.work_dir / "in" / str(entry["path"])
            if not artifact.is_file():
                raise Refused(
                    "ENGINE_PREPARE_FAILED",
                    "a Materialized IR was not mounted",
                    ir_id=entry.get("ir_id"),
                    path=entry.get("path"),
                )
            found = sha256_of(artifact)
            if found != entry.get("artifact_sha256"):
                raise Refused(
                    "ARTIFACT_INTEGRITY_ERROR",
                    "a Materialized IR does not hash to the digest the plan recorded",
                    ir_id=entry.get("ir_id"),
                    expected_sha256=entry.get("artifact_sha256"),
                    found_sha256=found,
                )

        checkpoint_path = request.get("checkpoint_path")
        if checkpoint_path is not None:
            checkpoint = json.loads(self.host_path(str(checkpoint_path)).read_text("utf-8"))
            if checkpoint.get("format") != CHECKPOINT_FORMAT:
                raise Refused(
                    "SCHEMA_VALIDATION_ERROR", "the checkpoint is not a checkpoint of this engine"
                )
            self.now = float(checkpoint["sim_time_s"])
            self.handovers = int(checkpoint["state"]["handovers"])
            self.commits = list(checkpoint["state"]["commits"])
        self.prepared = True
        return {
            "node_count": len(self.node_ids),
            "gnb_count": 1,
            "ue_count": max(len(self.node_ids) - 1, 0),
            "start_time_s": self.now,
            "build_plan_digest": self.plan_digest,
        }

    def step_until(self, request: dict[str, Any]) -> dict[str, Any]:
        self._require_prepared()
        target = float(request["target_time_s"])
        if target < self.now:
            raise Refused("ENGINE_EXECUTION_ERROR", "virtual time cannot move backwards")
        settled = min(target, self.duration_s)
        interval = float(request.get("progress_interval_s") or 0.0)
        cursor = self.now
        while interval > 0.0 and cursor + interval < settled:
            cursor += interval
            _write({"event": "progress", "sim_time_s": cursor, "packets": int(cursor * 10)})
        self.now = settled
        return {"settled_time_s": self.now, "handovers": self.handovers}

    def snapshot(self, request: dict[str, Any]) -> dict[str, Any]:
        self._require_prepared()
        views: dict[str, Any] = {}
        for target_id in request["target_ids"]:
            if not target_id.startswith("node:"):
                raise Refused("ENGINE_EXECUTION_ERROR", f"unknown target '{target_id}'")
            views[target_id] = {
                "sim_time_s": self.now,
                "target_id": target_id,
                "node_metrics": {"queue_depth": 2.0, "sinr_db": 12.5},
                "interface_state": {"serving_gnb_id": "gnb-1", "connected": True},
                "queue_depth": 2,
                "recent_sinr_db": 12.5,
                "recent_interference_dbm": -90.0,
                "active_neighbors": ["gnb-1"],
                "extra": {
                    "neighbor_rsrp_dbm": {"gnb-1": -80.5, "gnb-2": -95.0},
                    "serving_gnb_id": "gnb-1",
                    "prb_allocated": 4,
                    "prb_used": 4,
                    "position_m": [10.0, 20.0, 1.5],
                    "velocity_mps": 0.0,
                    "node_id": target_id[len("node:") :],
                },
            }
        return {"views": views}

    def apply_knob(self, request: dict[str, Any]) -> dict[str, Any]:
        self._require_prepared()
        commit = request["commit"]
        known = {knob["knob_id"] for knob in self.manifest.get("knobs", [])}
        if commit["knob_id"] not in known:
            raise Refused(
                "ENGINE_CAPABILITY_MISMATCH",
                f"this engine has no Control Knob '{commit['knob_id']}'",
                knob_id=commit["knob_id"],
            )
        self.commits.append(commit)
        return {"applied_boundary": commit["apply_boundary"], "apply_at_s": commit["apply_at_s"]}

    def checkpoint(self, request: dict[str, Any]) -> dict[str, Any]:
        self._require_prepared()
        target = self.host_path(str(request["out_path"]))
        crafted = next(
            (rule for rule in self.faults("checkpoint") if rule.get("action") == "raw_checkpoint"),
            None,
        )
        if crafted is not None:
            # Content no JSON writer would produce, declared with the digest that matches it.
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(crafted["text"], encoding="utf-8")
            return {"sim_time_s": crafted["sim_time_s"], "sha256": sha256_of(target)}
        document = {
            "format": CHECKPOINT_FORMAT,
            "build_plan_digest": self.plan_digest,
            "seed": self.seed,
            "sim_time_s": self.now,
            "state": {"handovers": self.handovers, "commits": self.commits},
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
        return {"sim_time_s": self.now, "sha256": sha256_of(target)}

    def collect(self, request: dict[str, Any]) -> dict[str, Any]:
        self._require_prepared()
        answer: dict[str, Any] = {}
        source = self.outputs()
        for name, field in OUTPUTS:
            origin = source / name
            if not origin.is_file():
                # A run that produced nothing of this kind reports no file for it.
                answer[field] = None
                continue
            target = self.work_dir / "out" / name
            shutil.copyfile(origin, target)
            answer[field] = self.engine_path(target)
            answer[field.removesuffix("_path") + "_sha256"] = sha256_of(target)
        return answer

    def shutdown(self, request: dict[str, Any]) -> dict[str, Any]:
        return {}

    def _require_prepared(self) -> None:
        if not self.prepared:
            raise Refused("ENGINE_EXECUTION_ERROR", "no run is assembled: call prepare first")


def _run_early_fault(rule: dict[str, Any], req_id: Any) -> int:
    """Carry out a fault that runs before the command; say whether to answer normally."""
    action = rule.get("action")
    if action == "malformed_json":
        _write_bytes(b"this line is not JSON\n")
    elif action == "non_utf8":
        _write_bytes(b'\xff\xfe{"req_id":' + str(req_id).encode() + b',"ok":true}\n')
    elif action == "json_array":
        _write_bytes(b"[1,2,3]\n")
    elif action == "crash":
        size = int(rule.get("stderr_bytes", 0))
        if size:
            sys.stderr.buffer.write(b"E" * size)
            sys.stderr.buffer.flush()
        _log({"event": "exit", "code": int(rule.get("code", 3))})
        sys.exit(int(rule.get("code", 3)))
    elif action == "hang":
        if rule.get("ignore_sigterm"):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while True:
            time.sleep(60)
    elif action == "raw_frame":
        # Written exactly as the rule gives it, for what no JSON writer would put on the wire,
        # such as a number too large for a double.
        _write_bytes(rule["text"].replace("{req_id}", str(req_id)).encode("utf-8") + b"\n")
    elif action == "wait_for_file":
        target = Path(rule["path"])
        deadline = time.monotonic() + float(rule.get("timeout_s", 60.0))
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    elif action == "silent":
        return _STAY_SILENT
    elif action == "refuse":
        _write(
            {
                "req_id": req_id,
                "ok": False,
                "error_code": rule.get("code", "ENGINE_EXECUTION_ERROR"),
                "message": rule.get("message", "refused by a fault"),
                "details": rule.get("details", {}),
            }
        )
        return _STAY_SILENT
    return _ANSWER_NORMALLY


def _perturbed(rule: dict[str, Any], answer: dict[str, Any], engine: Engine) -> dict[str, Any]:
    """Change what the engine reports the way a faulty engine would."""
    action = rule.get("action")
    if action == "wrong_req_id":
        return {**answer, "req_id": answer["req_id"] + int(rule.get("offset", 1))}
    if action == "no_ok":
        return {key: value for key, value in answer.items() if key != "ok"}
    if action == "override":
        return {**answer, **rule.get("fields", {})}
    if action == "unfold_member":
        # The form the runner had before its repair: what the answer carries under ``member`` is
        # put into the answer itself, as if the engine had never wrapped it.
        member = str(rule["member"])
        unfolded: dict[str, Any] = answer[member]
        return {key: value for key, value in answer.items() if key != member} | unfolded
    if action == "symlink_output":
        planted = engine.work_dir / "out" / str(rule.get("file", "checkpoint_out.json"))
        planted.unlink(missing_ok=True)
        planted.symlink_to(rule["target"])
        return answer
    if action == "tamper_output":
        name = str(rule.get("file", "packet_trace.parquet"))
        with (engine.work_dir / "out" / name).open("ab") as handle:
            handle.write(b"tampered")
    return answer


def serve(argv: list[str]) -> int:
    """Read requests until stdin closes or ``shutdown`` arrives; return the exit code."""
    work_dir = Path(argv[argv.index("--work-dir") + 1])
    engine = Engine(work_dir, int(argv[argv.index("--seed") + 1]))
    (work_dir / "out").mkdir(parents=True, exist_ok=True)
    _log({"event": "start", "argv": argv})
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            _log({"event": "exit", "code": 0, "reason": "stdin_closed"})
            return 0
        if not line.strip():
            continue
        try:
            request = json.loads(line)
        except ValueError:
            _write(
                {
                    "req_id": None,
                    "ok": False,
                    "error_code": "SCHEMA_VALIDATION_ERROR",
                    "message": "a request is not JSON",
                    "details": {},
                }
            )
            continue
        assert isinstance(request, dict)
        command = str(request.get("cmd", ""))
        _log({"event": "request", "req": request})

        handler = getattr(engine, command) if command in COMMANDS else None
        if handler is None:
            _write(
                {
                    "req_id": request.get("req_id"),
                    "ok": False,
                    "error_code": "ENGINE_EXECUTION_ERROR",
                    "message": f"unknown command '{command}'",
                    "details": {},
                }
            )
            continue

        rules = engine.faults(command)
        if any(
            _run_early_fault(rule, request.get("req_id")) == _STAY_SILENT
            for rule in rules
            if not rule.get("after")
        ):
            continue
        try:
            answer: dict[str, Any] = handler(request)
        except Refused as refused:
            _write(
                {
                    "req_id": request.get("req_id"),
                    "ok": False,
                    "error_code": refused.error_code,
                    "message": refused.message,
                    "details": refused.details,
                }
            )
            continue
        frame: dict[str, Any] = {"req_id": request.get("req_id"), "ok": True, **answer}
        for rule in rules:
            if rule.get("after"):
                frame = _perturbed(rule, frame, engine)
        replacing = [
            rule for rule in rules if rule.get("after") and rule.get("action") == "raw_frame"
        ]
        if replacing:
            _write_bytes(
                replacing[-1]["text"]
                .replace("{req_id}", str(request.get("req_id")))
                .encode("utf-8")
                + b"\n"
            )
        else:
            _write(frame)
        if command == "shutdown":
            _log({"event": "exit", "code": 0})
            return 0


def main() -> int:
    return serve(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
