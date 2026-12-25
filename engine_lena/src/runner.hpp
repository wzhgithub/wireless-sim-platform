// runner.hpp — the nine commands of the control protocol, as the engine answers them.
//
// protocol.hpp says what the frames are; this file says what each command does. The engine runs
// one run: prepare assembles it, the commands in between drive it, collect reports it, and
// shutdown ends it. Anything a command refuses raises EngineError, which becomes the error
// envelope of its answer.

#pragma once

#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <utility>

#include "canonical_traces.hpp"
#include "manifest.hpp"
#include "nr_bridge.hpp"
#include "protocol.hpp"
#include "sha256.hpp"

// What the engine says about itself: the releases it was built from and the architecture it was
// built for. The build defines them (engine_lena/CMakeLists.txt); without them the engine
// reports that it does not know, and the platform can see that it does not.
#ifndef WSIM_LENA_VERSION
#define WSIM_LENA_VERSION "unknown"
#endif
#ifndef WSIM_NS3_VERSION
#define WSIM_NS3_VERSION "unknown"
#endif
#ifndef WSIM_CPU_ARCH
#define WSIM_CPU_ARCH "unknown"
#endif

namespace wsim_lena {

class Runner {
 public:
  /// ``self_path`` is the runner's own executable, whose bytes identify the engine build.
  Runner(std::string work_dir,
         std::uint64_t seed,
         std::string self_path,
         std::string cpu_arch,
         std::string lena_version)
      : work_dir_(std::move(work_dir)),
        seed_(seed),
        self_path_(std::move(self_path)),
        cpu_arch_(std::move(cpu_arch)),
        lena_version_(std::move(lena_version)) {
    while (work_dir_.size() > 1 && work_dir_.back() == '/') {
      work_dir_.pop_back();
    }
  }

  /// Answer one request: the members of the answer, beside ``req_id`` and ``ok``.
  Json handle(const Json& request) {
    if (!request.is_object()) {
      throw EngineError(error_code::kSchemaValidation, "a request is a JSON object");
    }
    const Json* command = request.find("cmd");
    if (command == nullptr || !command->is_string()) {
      throw EngineError(error_code::kSchemaValidation, "a request names its command in 'cmd'");
    }
    const std::string name = command->as_string();
    if (name == "hello") return hello(request);
    if (name == "capability") return manifest::capability_manifest(cpu_arch_, lena_version_);
    if (name == "prepare") return prepare(request);
    if (name == "step_until") return step_until(request);
    if (name == "snapshot") return snapshot(request);
    if (name == "apply_knob") return apply_knob(request);
    if (name == "checkpoint") return checkpoint(request);
    if (name == "collect") return collect(request);
    if (name == "shutdown") {
      // Asked with or without a run: the platform ends a session for the manifest this way too.
      stopping_ = true;
      return Json::object();
    }
    throw EngineError(error_code::kSchemaValidation, "'" + name + "' is not a command of this engine",
                      Json::object().set("command", name));
  }

  /// Whether the engine was asked to shut down, and answers no more requests.
  bool stopping() const { return stopping_; }

  /// Release everything the simulator holds.
  void release() { bridge_.release(); }

 private:
  Json hello(const Json& request) {
    const Json* seed = request.find("seed");
    if (seed == nullptr || !seed->is_number() || seed->as_integer() < 0 ||
        static_cast<std::uint64_t>(seed->as_integer()) != seed_) {
      // The platform sends the seed it started the engine with, so a greeting that does not
      // match is this engine's fault and not the request's.
      throw EngineError(error_code::kExecution,
                        "this engine was started with another seed than it was greeted with",
                        Json::object().set("expected_seed", seed_).set("found_seed", seed ? *seed : Json()));
    }
    const Json* version = request.find("protocol_version");
    if (version == nullptr || !version->is_string() || version->as_string() != kProtocolVersion) {
      throw EngineError(error_code::kExecution,
                        "this engine speaks another version of the control protocol than the"
                        " greeting names",
                        Json::object().set("expected_protocol_version", kProtocolVersion)
                            .set("found_protocol_version", version ? *version : Json()));
    }
    Json answer = Json::object();
    answer.set("protocol_version", kProtocolVersion);
    answer.set("engine_id", kEngineId);
    answer.set("lena_version", lena_version_);
    answer.set("ns3_version", WSIM_NS3_VERSION);
    answer.set("capability_api", kCapabilityApi);
    answer.set("image_digest", "sha256:" + self_digest());
    answer.set("seed", seed_);
    return answer;
  }

  std::string self_digest() const {
    std::error_code ignored;
    const std::filesystem::path self = std::filesystem::read_symlink("/proc/self/exe", ignored);
    const std::string path = ignored ? self_path_ : self.string();
    try {
      return sha256_file_hex(path);
    } catch (const std::exception&) {
      return std::string(64, '0');  // a build that cannot read itself cannot identify itself
    }
  }

  Json prepare(const Json& request) {
    if (assembled_) {
      throw EngineError(error_code::kExecution, "the engine assembles one run, and one is assembled");
    }
    const std::string plan_path = inside(request.string("build_plan_path"), "in");
    const Json plan = read_json_file(plan_path);
    // Every file the plan relies on is what the platform recorded before the run uses any.
    const Json* manifest = request.find("ir_manifest");
    const Json* files = manifest == nullptr ? nullptr : manifest->find("ir");
    if (files != nullptr) {
      for (const Json& entry : files->items()) {
        const std::string path = inside(work_dir_ + "/in/" + entry.string("path"), "in");
        const std::string found = sha256_file_hex(path);
        if (found != entry.string("artifact_sha256")) {
          throw EngineError(error_code::kArtifactIntegrity,
                            "a Materialized IR of the run does not hash to the digest the plan recorded",
                            Json::object()
                                .set("ir_id", entry.string("ir_id"))
                                .set("expected_sha256", entry.string("artifact_sha256"))
                                .set("found_sha256", found));
        }
      }
    }
    build_plan_digest_ = plan.string("build_plan_digest");
    const nr::Bridge::Counts counts = bridge_.assemble(plan, nr::Bridge::Parameters{}, seed_);
    assembled_ = true;
    const Json* checkpoint = request.find("checkpoint_path");
    if (checkpoint != nullptr && !checkpoint->is_null()) {
      resume(read_json_file(inside(checkpoint->as_string(), "in")));
    }
    Json answer = Json::object();
    answer.set("node_count", counts.nodes);
    answer.set("gnb_count", counts.gnbs);
    answer.set("ue_count", counts.ues);
    answer.set("start_time_s", bridge_.now());
    answer.set("build_plan_digest", build_plan_digest_);
    answer.set("handovers", bridge_.handovers());
    return answer;
  }

  /// Bring the run to the instant a checkpoint was taken at (see nr_bridge.hpp).
  void resume(const Json& checkpoint) {
    if (!checkpoint.is_object() || checkpoint.string("format") != "wsim-lena-checkpoint/1") {
      throw EngineError(error_code::kSchemaValidation,
                        "the file is not a checkpoint of this engine");
    }
    const double at = checkpoint.number("sim_time_s");
    if (!std::isfinite(at) || at < 0.0) {
      throw EngineError(error_code::kSchemaValidation,
                        "the checkpoint does not say at what virtual time it was taken");
    }
    const Json* commits = checkpoint.find("commits");
    if (commits != nullptr) {
      bridge_.replay(*commits);
    }
    bridge_.advance(at, 0.0, [](double) {});
  }

  Json step_until(const Json& request) {
    require_run();
    const double target = request.number("target_time_s");
    if (!std::isfinite(target) || target < 0.0) {
      throw EngineError(error_code::kSchemaValidation, "target_time_s is a finite non-negative number");
    }
    if (target < bridge_.now()) {
      throw EngineError(error_code::kExecution,
                        "virtual time cannot move backwards: the run is at another instant",
                        Json::object().set("sim_time_s", bridge_.now()).set("target_time_s", target));
    }
    const double interval = request.number_or("progress_interval_s", 0.0);
    std::FILE* out = stdout;
    bridge_.advance(target, interval > 0.0 ? interval : 0.0, [out](double at) {
      Json progress = Json::object();
      progress.set("event", kProgressEvent);
      progress.set("sim_time_s", at);
      write_frame(out, progress);
    });
    Json answer = Json::object();
    answer.set("settled_time_s", bridge_.now());
    answer.set("handovers", bridge_.handovers());
    return answer;
  }

  Json snapshot(const Json& request) {
    require_run();
    Json views = Json::object();
    for (const Json& target : request.items("target_ids")) {  // an array, or the request is refused
      const std::string id = target.as_string();
      if (!bridge_.knows(id)) {
        throw EngineError(error_code::kExecution, "no node of this run is named '" + id + "'",
                          Json::object().set("target_id", id));
      }
      views.set(id, bridge_.view(id));
    }
    Json answer = Json::object();
    answer.set("views", std::move(views));
    return answer;
  }

  Json apply_knob(const Json& request) {
    require_run();
    const Json* commit = request.find("commit");
    if (commit == nullptr || !commit->is_object()) {
      throw EngineError(error_code::kSchemaValidation, "apply_knob carries a commit");
    }
    bridge_.apply(*commit);
    Json answer = Json::object();
    answer.set("applied_boundary", commit->string("apply_boundary"));
    answer.set("apply_at_s", commit->number("apply_at_s"));
    return answer;
  }

  Json checkpoint(const Json& request) {
    require_run();
    const std::string path = inside(request.string("out_path"), "out");
    Json document = Json::object();
    document.set("format", "wsim-lena-checkpoint/1");
    document.set("build_plan_digest", build_plan_digest_);
    document.set("seed", seed_);
    document.set("sim_time_s", bridge_.now());
    document.set("method", "deterministic_reexecution");
    document.set("handovers", bridge_.handovers());
    document.set("commits", bridge_.recorded_commits());
    write_json_file(path, document);
    Json answer = Json::object();
    answer.set("sim_time_s", bridge_.now());
    answer.set("sha256", sha256_file_hex(path));
    return answer;
  }

  Json collect(const Json& /*request*/) {
    require_run();
    const std::string out = work_dir_ + "/out";
    std::filesystem::create_directories(out);
    bridge_.packet_trace().write(out + "/packet_trace.parquet", canonical::kPacketTraceArrowSchema,
                                 canonical::trace_metadata(canonical::kPacketTraceKind));
    bridge_.event_trace().write(out + "/event_trace.parquet", canonical::kEventTraceArrowSchema,
                                canonical::trace_metadata(canonical::kEventTraceKind));
    Json summary = Json::object();
    summary.set("format", "wsim-lena-run-summary/1");
    summary.set("build_plan_digest", build_plan_digest_);
    summary.set("seed", seed_);
    summary.set("sim_time_s", bridge_.now());
    summary.set("metrics_summary", bridge_.metrics());
    summary.set("termination_reason", "completed");
    Json warnings = Json::array();
    for (const std::string& warning : bridge_.warnings()) {
      warnings.push(warning);
    }
    summary.set("warnings", std::move(warnings));
    summary.set("handovers", bridge_.handovers());
    summary.set("slot_duration_s", bridge_.slot_duration_s());
    write_json_file(out + "/summary.json", summary);

    Json answer = Json::object();
    const char* files[][2] = {{"summary", "summary.json"}, {"packet_trace", "packet_trace.parquet"}, {"event_trace", "event_trace.parquet"}};
    for (auto& [member, file] : files) {
      answer.set(std::string(member) + "_path", out + "/" + file);
      answer.set(std::string(member) + "_sha256", sha256_file_hex(out + "/" + file));
    }
    // The engine reports no PRB trace (see nr_bridge.hpp): the platform reads its absence as such.
    answer.set("prb_trace_path", Json());
    answer.set("prb_trace_sha256", Json());
    return answer;
  }

  void require_run() const {
    if (!assembled_) {
      throw EngineError(error_code::kExecution,
                        "no run is assembled: prepare comes before every other command");
    }
  }

  /// Check that ``reported`` names a file of the run's ``directory`` ("in" or "out"), and return it.
  std::string inside(const std::string& reported, const char* directory) const {
    const std::string root = work_dir_ + "/" + directory;
    const bool inside_root = reported == root || reported.compare(0, root.size() + 1, root + "/") == 0;
    std::filesystem::path path(reported);
    bool climbs = false;
    for (const auto& part : path) {
      climbs = climbs || part == "..";
    }
    if (!inside_root || climbs) {
      throw EngineError(error_code::kSchemaValidation,
                        std::string("a path the platform gave is not inside the run directory's '") +
                            directory + "' directory",
                        Json::object().set("path", reported));
    }
    return reported;
  }

  static Json read_json_file(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
      throw EngineError(error_code::kPrepareFailed, "cannot open '" + path + "'");
    }
    std::ostringstream text;
    text << in.rdbuf();
    try {
      return Json::parse(text.str());
    } catch (const JsonError& error) {
      throw EngineError(error_code::kSchemaValidation, "'" + path + "' is not JSON: " + error.what());
    }
  }

  static void write_json_file(const std::string& path, const Json& document) {
    const std::string temporary = path + ".tmp";
    {
      std::ofstream out(temporary, std::ios::binary);
      out << document.dump() << "\n";
      out.close();
      if (!out) {
        throw EngineError(error_code::kExecution, "cannot write '" + path + "'");
      }
    }
    std::error_code error;
    std::filesystem::rename(temporary, path, error);
    if (error) {
      throw EngineError(error_code::kExecution, "cannot put '" + path + "' in place: " + error.message());
    }
  }

  std::string work_dir_;
  std::uint64_t seed_;
  std::string self_path_;
  std::string cpu_arch_;
  std::string lena_version_;
  nr::Bridge bridge_;
  bool assembled_ = false;
  bool stopping_ = false;
  std::string build_plan_digest_;
};

}  // namespace wsim_lena
