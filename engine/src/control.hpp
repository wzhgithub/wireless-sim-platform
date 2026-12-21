// The engine's control protocol: JSON lines over stdin and stdout (ADR-0009 tick-batching).
//
// The Python `Ns3EngineAdapter` starts the engine with `--run --serve` and drives it with one
// JSON object per line; the engine answers every command with exactly one JSON object on its own
// line. Bulk results never travel through the pipe: a `collect` command writes
// `<out-dir>/run_result.json` and answers with its name.
//
//   engine -> adapter   {"event": "ready", "protocol": "wsim-engine-control/1", ...}
//   adapter -> engine   {"id": 1, "command": "step_until", "target_time_s": 5.0}
//   engine -> adapter   {"id": 1, "ok": true, "sim_time_s": 5.0, "finished": false}
//   adapter -> engine   {"id": 2, "command": "snapshot", "target_ids": ["node:a"]}
//   engine -> adapter   {"id": 2, "ok": true, "sim_time_s": 5.0, "views": {"node:a": {...}}}
//   adapter -> engine   {"id": 3, "command": "apply_knob", "commit": {...ScheduledKnobCommit...}}
//   engine -> adapter   {"id": 3, "ok": true, "applied": true, "effective_at_s": 5.0}
//   adapter -> engine   {"id": 4, "command": "collect"}
//   engine -> adapter   {"id": 4, "ok": true, "result_path": "run_result.json", ...}
//   adapter -> engine   {"id": 5, "command": "close"}
//   engine -> adapter   {"id": 5, "ok": true}
//
// A refused command is answered, not fatal: `{"id": ..., "ok": false, "error": {code, message,
// details}}`, and the engine keeps serving. End of input ends the session without writing results.
#pragma once

#include <cstdint>
#include <filesystem>
#include <istream>
#include <ostream>
#include <string>

#include "simulation.hpp"

namespace wsim::engine::control {

/// What the engine reports about the run it was started with.
struct RunInfo {
    std::string build_plan_digest;
    std::int64_t seed = 0;
};

/// Name of the result file inside the output directory.
inline constexpr std::string_view kResultFileName = "run_result.json";

/// Write the run result envelope to `<out_dir>/run_result.json` and return its name.
std::string write_run_result(const std::filesystem::path& out_dir, const SimulationEngine& engine,
                             const RunInfo& info);

/// Serve commands until a `close` command or the end of `input`. Returns the process exit code.
int serve(std::istream& input, std::ostream& output, SimulationEngine& engine, const RunInfo& info,
          const std::filesystem::path& out_dir);

}  // namespace wsim::engine::control
