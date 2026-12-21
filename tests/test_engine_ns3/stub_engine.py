"""An executable stand-in for ``wsim_engine``: the control protocol, with injectable failures.

The stub speaks the protocol of ``engine/src/control.hpp`` exactly as the engine does — the same
command line, the same ``ready`` greeting, the same commands and answers — so the adapter is
tested across a real process boundary. What it simulates is deliberately simple and
deterministic: every traffic flow contributes one delivered hop per packet its rate produces
before the engine's clock, which makes the output depend on the plan, the seed and the stepping.

Failures are injected through a JSON document whose path is in the environment variable
``WSIM_STUB_ENGINE_CONFIG``:

``manifest_path``           print this manifest file for ``--export-manifest``
``manifest_stdout``         ``"garbage"``: print something that is not JSON instead
``startup``                 ``{"exit_code", "stderr", "stdout", "sleep_s", "ignore_sigterm"}``
``step``                    ``{"sleep_s"}``: stall before answering ``step_until``
``crash_on``                ``{"command", "exit_code", "stderr"}``: exit abruptly on a command
``refuse_knobs``            answer every ``apply_knob`` with an error
``malformed_snapshot``      answer ``snapshot`` with a view that breaks ``SimViewSnapshot``
``result``                  how ``collect`` writes its result (see :data:`RESULT_MODES`)
``record_argv_to``          append the command line and working directory to this file
``record_pid_to``           append the process id to this file at startup
``ignore_sigterm``          survive being terminated (to exercise the kill escalation)
``ignore_close``            acknowledge ``close`` but keep running (likewise)
``greeting``                members merged into the ``ready`` greeting (to make it disagree)
``protocol_garbage``        ``"before_greeting"`` or a command name: write a line that is not
                            JSON on the protocol stream at that point
``malformed_answer``        a command name: answer it without the boolean ``ok`` member
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

CONFIG_VARIABLE = "WSIM_STUB_ENGINE_CONFIG"

#: Environment variable naming the manifest the stub reports when its configuration names none
#: (the bundled ``engine/capability_manifest.json``): the stub is copied elsewhere to run, so it
#: cannot find that file from its own location.
DEFAULT_MANIFEST_VARIABLE = "WSIM_STUB_BUNDLED_MANIFEST"

#: What ``collect`` writes. ``valid`` is a well-formed result; every other mode breaks it in one
#: specific way, so that each way the adapter must detect is exercised.
RESULT_MODES = (
    "valid",
    "missing",
    "not_json",
    "bad_format",
    "bad_digest",
    "bad_seed",
    "bad_metrics",
    "bad_records",
    "bad_termination",
    "trace",
    "trace_bad_digest",
    "trace_bad_columns",
    "trace_missing",
)

_PROTOCOL = "wsim-engine-control/1"
_RESULT_FORMAT = "wsim-engine-run-result/1"
_TRACE_NAME = "packet_events.parquet"
#: The interface id of the test profiles.
INTERFACE = "rf0"

_TRACE_FIELDS = (
    ("sim_time_s", "float64"),
    ("flow_id", "string"),
    ("flow_packet_id", "string"),
    ("hop_id", "int64"),
    ("transmission_id", "string"),
    ("attempt_id", "int64"),
    ("src_node_id", "string"),
    ("src_interface_id", "string"),
    ("dst_node_id", "string"),
    ("dst_interface_id", "string"),
    ("delivered_hop", "bool_"),
    ("delivered_e2e", "bool_"),
    ("rx_power_dbm", "float64"),
    ("interference_dbm", "float64"),
    ("noise_dbm", "float64"),
    ("effective_sinr_db", "float64"),
    ("per", "float64"),
    ("failure_reason", "string"),
    ("rng_stream_id", "string"),
)


def write_trace(path: Path, records: list[dict[str, Any]]) -> int:
    """Write packet records as a Parquet trace with the columns of the adapter's contract.

    pyarrow is imported here and not at startup: importing it costs most of a second, and the
    stub starts for every engine launch.
    """
    import pyarrow as pa  # noqa: PLC0415
    import pyarrow.parquet as pq  # noqa: PLC0415

    schema = pa.schema([(name, getattr(pa, kind)()) for name, kind in _TRACE_FIELDS])
    flat = [{**record, **record["lineage"]} for record in records]
    pq.write_table(pa.Table.from_pylist(flat, schema=schema), path)
    return len(flat)


class Refused(Exception):
    """A command this stub answers with an error instead of carrying it out."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def load_config() -> dict[str, Any]:
    path = os.environ.get(CONFIG_VARIABLE)
    if not path:
        return {}
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    return document if isinstance(document, dict) else {}


class Run:
    """The stub's idea of a run: the plan it was given, a clock, and a little radio state.

    What it simulates is simple but shaped like the real thing. Packets follow the plan's
    Logical Links hop by hop from their source to their destination, so a relayed packet yields
    one record per hop; a packet without a route is recorded as ``NO_ROUTE``. Control Knob
    commits change radio state, which snapshots report; a bound PER table changes the PER.
    """

    def __init__(
        self, plan: dict[str, Any], seed: int, manifest: dict[str, Any], ir_dir: Path | None
    ):
        self.plan = plan
        self.seed = seed
        self.manifest = manifest
        self.time_s = 0.0
        scenario = plan["expanded_scenario"]
        self.duration_s: float = scenario["duration_s"]
        self.flows: list[dict[str, Any]] = sorted(
            scenario["traffic_flows"].values(), key=lambda flow: flow["flow_id"]
        )
        self.links: dict[tuple[str, str], dict[str, Any]] = {
            (link["src_node_id"], link["dst_node_id"]): link
            for link in scenario["logical_links"].values()
        }
        self.interfaces: dict[str, dict[str, Any]] = {}
        for node_id, node in sorted(scenario["nodes"].items()):
            profile = scenario["node_profiles"][node["profile_id"]]
            for spec in sorted(profile["interfaces"], key=lambda item: item["interface_id"]):
                self.interfaces[f"{node_id}/{spec['interface_id']}"] = {
                    "tx_power_dbm": spec["tx_power_dbm"],
                    "band_center_hz": spec["band_center_hz"],
                    "bandwidth_hz": spec["bandwidth_hz"],
                    "transmitting": False,
                    "sleeping": False,
                }
        self.per_table_bound = self._per_table_is_shipped(scenario, ir_dir)

    def _per_table_is_shipped(self, scenario: dict[str, Any], ir_dir: Path | None) -> bool:
        """Whether a PER table some Radio Interface refers to was shipped with the run."""
        bound = {
            spec["per_table_ref"]
            for profile in scenario["node_profiles"].values()
            for spec in profile["interfaces"]
            if spec.get("per_table_ref")
        }
        if not bound or ir_dir is None:
            return False
        ir_map = json.loads((ir_dir / "ir_map.json").read_text(encoding="utf-8"))
        shipped = {entry["ir_id"] for entry in ir_map["ir"] if entry["kind"] == "per_lookup_table"}
        return bool(bound & shipped)

    def step_until(self, target_time_s: float) -> None:
        if not math.isfinite(target_time_s) or target_time_s < self.time_s:
            raise Refused("ENGINE_STATE_ERROR", "cannot step backwards")
        self.time_s = min(target_time_s, self.duration_s)

    def _route(self, source: str, destination: str) -> list[dict[str, Any]]:
        """Hop-minimal path of Logical Links from `source` to `destination` (breadth first)."""
        frontier: list[tuple[str, list[dict[str, Any]]]] = [(source, [])]
        seen = {source}
        while frontier:
            node, path = frontier.pop(0)
            if node == destination:
                return path
            for (src, dst), link in sorted(self.links.items()):
                if src == node and dst not in seen:
                    seen.add(dst)
                    frontier.append((dst, [*path, link]))
        return []

    def records(self) -> list[dict[str, Any]]:
        """Every hop of every packet the flows produced before the clock."""
        records: list[dict[str, Any]] = []
        per = 0.0 if self.per_table_bound else 0.001
        for flow in self.flows:
            rate = float(flow["model"]["params"]["rate_pps"])
            produced = math.floor(min(self.time_s, float(flow["stop_s"])) * rate) - math.floor(
                float(flow["start_s"]) * rate
            )
            hops = self._route(flow["src_node_id"], flow["dst_node_id"])
            for index in range(produced):
                packet_id = f"{flow['flow_id']}:{index}"
                lineage = {
                    "flow_id": flow["flow_id"],
                    "flow_packet_id": packet_id,
                    "attempt_id": 1,
                }
                base = {
                    "src_interface_id": INTERFACE,
                    "dst_interface_id": INTERFACE,
                    "rx_power_dbm": -60.0 + (self.seed % 7),
                    "interference_dbm": -90.0,
                    "noise_dbm": -96.0,
                    "effective_sinr_db": 30.0 + (self.seed % 7),
                    "per": per,
                    "rng_stream_id": "phy/crc",
                }
                if not hops:
                    records.append(
                        {
                            "sim_time_s": (index + 1) / rate,
                            "lineage": {**lineage, "hop_id": 0, "transmission_id": ""},
                            "src_node_id": flow["src_node_id"],
                            "dst_node_id": flow["dst_node_id"],
                            "delivered_hop": False,
                            "delivered_e2e": False,
                            "failure_reason": "NO_ROUTE",
                            **base,
                        }
                    )
                    continue
                for hop_id, link in enumerate(hops):
                    records.append(
                        {
                            "sim_time_s": (index + 1) / rate + 0.004 * (hop_id + 1),
                            "lineage": {
                                **lineage,
                                "hop_id": hop_id,
                                "transmission_id": f"{packet_id}:h{hop_id}:a1",
                            },
                            "src_node_id": link["src_node_id"],
                            "dst_node_id": link["dst_node_id"],
                            "delivered_hop": True,
                            "failure_reason": None,
                            "delivered_e2e": hop_id == len(hops) - 1,
                            **base,
                        }
                    )
        return records

    def _members(self, target_id: str) -> list[str]:
        """The ``node/interface`` keys a target covers; ``KeyError`` for an unknown target."""
        level, _, name = target_id.partition(":")
        scenario = self.plan["expanded_scenario"]
        if level == "iface":
            # The interfaces of one node: `snapshot` narrows this to the named one.
            name = name.partition(":")[0]
        if target_id == "global":
            nodes = sorted(scenario["nodes"])
        elif level in ("node", "iface") and name in scenario["nodes"]:
            nodes = [name]
        elif level == "subnet" and any(
            name in node["subnet_ids"] for node in scenario["nodes"].values()
        ):
            nodes = [
                node_id
                for node_id, node in sorted(scenario["nodes"].items())
                if name in node["subnet_ids"]
            ]
        else:
            raise KeyError(target_id)
        return [key for key in self.interfaces if key.split("/")[0] in nodes]

    def snapshot(self, target_id: str) -> dict[str, Any]:
        try:
            keys = self._members(target_id)
        except KeyError:
            raise Refused(
                "ENGINE_STATE_ERROR", f"no target '{target_id}' in this scenario"
            ) from None
        if target_id.startswith("iface:"):
            node, _, interface = target_id[len("iface:") :].partition(":")
            keys = [f"{node}/{interface}"] if f"{node}/{interface}" in keys else []
        return {
            "sim_time_s": self.time_s,
            "target_id": target_id,
            "node_metrics": {"queue_depth": 0.0},
            "interface_state": {key: dict(self.interfaces[key]) for key in keys},
            "queue_depth": 0,
            "recent_sinr_db": None,
            "recent_interference_dbm": None,
            "active_neighbors": [],
        }

    def apply_knob(self, commit: dict[str, Any]) -> dict[str, Any]:
        knobs = {knob["knob_id"]: knob for knob in self.manifest["knobs"]}
        knob = knobs.get(commit.get("knob_id", ""))
        if knob is None:
            raise Refused("ENGINE_VALIDATION_ERROR", f"unknown Control Knob {commit['knob_id']!r}")
        if commit.get("apply_boundary") != knob["apply_boundary"]:
            raise Refused("ENGINE_VALIDATION_ERROR", "the commit declares another boundary")
        target_id = str(commit.get("target_id"))
        try:
            keys = self._members(target_id)
        except KeyError:
            raise Refused(
                "ENGINE_STATE_ERROR", f"no target '{target_id}' in this scenario"
            ) from None
        if knob["knob_id"] == "radio.tx_power_dbm":
            for key in keys:
                self.interfaces[key]["tx_power_dbm"] = commit["value"]
        return {"applied": True, "effective_at_s": commit["apply_at_s"]}

    def write_result(self, out_dir: Path, mode: str, config: dict[str, Any] | None = None) -> str:
        """Write ``run_result.json`` in the state `mode` asks for; return the file's name."""
        config = config or {}
        records = self.records()
        delivered = sum(record["delivered_e2e"] for record in records)
        result: dict[str, Any] = {
            "format": _RESULT_FORMAT,
            "engine": {"engine_capability_api": self.manifest["engine_capability_api"]},
            "build_plan_digest": self.plan["build_plan_digest"],
            "seed": self.seed,
            "sim_time_s": self.time_s,
            "termination_reason": "completed"
            if self.time_s >= self.duration_s
            else "stopped_early",
            "metrics_summary": {
                "total_e2e_packets_sent": delivered,
                "total_e2e_packets_delivered": delivered,
                "e2e_delivery_ratio": 1.0 if records else 0.0,
                "total_hop_transmissions": len(records),
                "total_hop_successes": delivered,
                "mean_e2e_delay_ms": 4.0 if records else 0.0,
                "mean_sinr_db": 30.0 if records else None,
                "failure_reason_counts": {},
                "interference_edges_evaluated": 6,
                "control_decisions_count": 0,
                "control_fallback_count": 0,
            },
            "packet_records": records,
            "packet_trace": None,
            "warnings": ["this result was produced by the executable engine stub"],
        }
        if mode == "trace":
            write_trace(out_dir / _TRACE_NAME, records)
            if config.get("trace_corrupt"):
                # The digest is computed from what was written, then the file is damaged.
                pass
            result["packet_records"] = None
            result["packet_trace"] = {
                "path": _TRACE_NAME,
                "sha256": hashlib.sha256((out_dir / _TRACE_NAME).read_bytes()).hexdigest(),
                "rows": len(records),
            }
            if config.get("trace_corrupt"):
                trace_path = out_dir / _TRACE_NAME
                trace_path.write_bytes(trace_path.read_bytes()[:-2] + b"\x00\x00")
        elif mode == "trace_bad_digest":
            result["packet_trace"] = {"path": "run_result.json", "sha256": "0" * 64, "rows": 4}
        elif mode == "trace_bad_columns":
            write_bad_trace(out_dir / _TRACE_NAME)
            result["packet_trace"] = {
                "path": _TRACE_NAME,
                "sha256": hashlib.sha256((out_dir / _TRACE_NAME).read_bytes()).hexdigest(),
                "rows": 1,
            }
        elif mode == "trace_missing":
            result["packet_trace"] = {"path": _TRACE_NAME, "sha256": "0" * 64, "rows": 4}
        elif mode == "bad_digest":
            result["build_plan_digest"] = "0" * 64
        elif mode == "bad_seed":
            result["seed"] = self.seed + 1
        elif mode == "bad_metrics":
            result["metrics_summary"] = {"total_e2e_packets_sent": "many"}
        elif mode == "bad_records":
            result["packet_records"] = [{"sim_time_s": "soon"}]
        elif mode == "bad_termination":
            result["termination_reason"] = ""
        if mode == "not_json":
            (out_dir / "run_result.json").write_text("this is not JSON", encoding="utf-8")
        elif mode == "bad_format":
            result["format"] = "another-engine-result/7"
            _write_json(out_dir, result)
        elif mode != "missing":
            _write_json(out_dir, result)
        return "run_result.json"


def write_bad_trace(path: Path) -> None:
    """A readable Parquet trace whose columns are not those of the trace contract."""
    import pyarrow as pa  # noqa: PLC0415
    import pyarrow.parquet as pq  # noqa: PLC0415

    pq.write_table(pa.table({"sim_time_s": [0.1], "unexpected": [1]}), path)


def _write_json(out_dir: Path, document: dict[str, Any]) -> None:
    (out_dir / "run_result.json").write_text(json.dumps(document), encoding="utf-8")


def default_manifest(config: dict[str, Any]) -> Path:
    """The manifest file this stub reports."""
    if config.get("manifest_path"):
        return Path(str(config["manifest_path"]))
    return Path(os.environ.get(DEFAULT_MANIFEST_VARIABLE) or "engine/capability_manifest.json")


def export_manifest(config: dict[str, Any]) -> int:
    if config.get("manifest_stdout") == "garbage":
        sys.stdout.write("this is not a manifest\n")
        return 0
    sys.stdout.write(default_manifest(config).read_text(encoding="utf-8"))
    return 0


def serve(run: Run, config: dict[str, Any], out_dir: Path) -> int:
    manifest = run.manifest
    greeting = {
        "event": "ready",
        "protocol": _PROTOCOL,
        "engine_capability_api": manifest["engine_capability_api"],
        "build_plan_digest": run.plan["build_plan_digest"],
        "seed": run.seed,
        "sim_time_s": 0.0,
        "duration_s": run.duration_s,
    }
    greeting.update(config.get("greeting") or {})
    if config.get("protocol_garbage") == "before_greeting":
        sys.stdout.write("wsim_engine: starting up\n")
    sys.stdout.write(json.dumps(greeting) + "\n")
    sys.stdout.flush()
    crash_on = config.get("crash_on") or {}
    for line in sys.stdin:
        if not line.strip():
            continue
        command = json.loads(line)
        name = command.get("command")
        request_id = command.get("id")
        if name == crash_on.get("command"):
            sys.stderr.write(str(crash_on.get("stderr", "")) + "\n")
            return int(crash_on.get("exit_code", 1))
        answer: dict[str, Any]
        try:
            answer = _answer(run, config, out_dir, name, command)
        except Refused as refused:
            answer = {
                "ok": False,
                "error": {"code": refused.code, "message": refused.message, "details": {}},
            }
        answer["id"] = request_id
        if config.get("malformed_answer") == name:
            answer = {"id": request_id}  # an answer without the boolean the protocol requires
        if config.get("protocol_garbage") == name:
            sys.stdout.write("wsim_engine: step complete\n")
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()
        if name == "close":
            if config.get("record_close_to"):
                # Left behind only if the engine was allowed to act on the close command.
                Path(str(config["record_close_to"])).write_text("closed", encoding="utf-8")
            if config.get("ignore_close"):
                time.sleep(3600.0)  # a stubborn engine that will not leave on request
            return 0
    return 0


def _answer(
    run: Run,
    config: dict[str, Any],
    out_dir: Path,
    name: Any,
    command: dict[str, Any],
) -> dict[str, Any]:
    if name == "step_until":
        step = config.get("step") or {}
        if step.get("sleep_s"):
            time.sleep(float(step["sleep_s"]))
        run.step_until(float(command["target_time_s"]))
        return {"ok": True, "sim_time_s": run.time_s, "finished": run.time_s >= run.duration_s}
    if name == "snapshot":
        views = {}
        for target_id in command["target_ids"]:
            view = run.snapshot(target_id)
            if config.get("malformed_snapshot"):
                del view["target_id"]
            views[target_id] = view
        return {"ok": True, "sim_time_s": run.time_s, "views": views}
    if name == "apply_knob":
        if config.get("refuse_knobs"):
            raise Refused(
                "ENGINE_VALIDATION_ERROR",
                f"the stub refuses every commit of {command['commit']['knob_id']!r}",
            )
        return {"ok": True, **run.apply_knob(command["commit"])}
    if name == "collect":
        out_dir.mkdir(parents=True, exist_ok=True)
        mode = str(config.get("result", "valid"))
        return {
            "ok": True,
            "result_path": run.write_result(out_dir, mode, config),
            "sim_time_s": run.time_s,
            "finished": run.time_s >= run.duration_s,
        }
    if name == "close":
        return {"ok": True}
    raise Refused("ENGINE_STATE_ERROR", f"unknown command '{name}'")


def apply_startup(startup: dict[str, Any]) -> int | None:
    """Do what the ``startup`` configuration asks before any command runs."""
    if startup.get("sleep_s"):
        time.sleep(float(startup["sleep_s"]))
    if startup.get("stdout"):
        sys.stdout.write(str(startup["stdout"]) + "\n")
        sys.stdout.flush()
    if startup.get("stderr"):
        sys.stderr.write(str(startup["stderr"]) + "\n")
    if "exit_code" in startup:
        return int(startup["exit_code"])
    return None


def main(argv: list[str]) -> int:
    config = load_config()
    if config.get("record_argv_to"):
        with Path(str(config["record_argv_to"])).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\n")
    if config.get("ignore_sigterm"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if config.get("record_pid_to"):
        with Path(str(config["record_pid_to"])).open("a", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()}\n")
    exit_code = apply_startup(config.get("startup") or {})
    if exit_code is not None:
        return exit_code

    if "--export-manifest" in argv:
        return export_manifest(config)

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--plan")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--out-dir")
    parser.add_argument("--ir-dir")
    parser.add_argument("--serve", action="store_true")
    options = parser.parse_args(argv[1:])  # argv[0] is the program, as for the real engine

    out_dir = Path(str(options.out_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = json.loads(Path(str(options.plan)).read_text(encoding="utf-8"))
    manifest = json.loads(default_manifest(config).read_text(encoding="utf-8"))
    ir_dir = Path(options.ir_dir) if options.ir_dir else None
    run = Run(plan, int(options.seed or 0), manifest, ir_dir)
    if not options.serve:
        run.step_until(run.duration_s)
        run.write_result(out_dir, "valid")
        return 0
    return serve(run, config, out_dir)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
