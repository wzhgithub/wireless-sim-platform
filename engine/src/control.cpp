#include "control.hpp"

#include <fstream>
#include <system_error>
#include <utility>

#include "build_info.hpp"
#include "capability_manifest.hpp"
#include "errors.hpp"

namespace wsim::engine::control {

namespace {

namespace error = engine_error_code;
using json::Value;

constexpr std::string_view kProtocol = "wsim-engine-control/1";
constexpr std::string_view kResultFormat = "wsim-engine-run-result/1";

/// Replace `path` with `text` through a temporary file in the same directory, so a reader never
/// sees a half-written result.
void write_atomically(const std::filesystem::path& path, const std::string& text) {
    const std::filesystem::path temporary = path.string() + ".tmp";
    {
        std::ofstream out(temporary, std::ios::binary | std::ios::trunc);
        if (!out) {
            throw EngineError(error::kInternal, "cannot create '" + temporary.string() + "'",
                              Value::object_of({{"path", temporary.string()}}));
        }
        out << text;
    }
    std::error_code failure;
    std::filesystem::rename(temporary, path, failure);
    if (failure) {
        std::filesystem::remove(temporary, failure);
        throw EngineError(error::kInternal, "cannot write '" + path.string() + "'",
                          Value::object_of({{"path", path.string()}}));
    }
}

Value refusal(const Value& id, const EngineError& reason) {
    return Value::object_of({{"id", id}, {"ok", false}, {"error", reason.to_json()}});
}

Value accepted(const Value* id, Value fields) {
    Value response = Value::object_of({{"id", id != nullptr ? *id : Value(nullptr)}, {"ok", true}});
    for (auto& [key, value] : fields.as_object()) {
        response.set(key, std::move(value));
    }
    return response;
}

/// The `id` of a command line, when it has an integer one, to correlate a refusal with it.
Value id_of(const std::string& line) {
    try {
        const Value command = Value::parse(line);
        const Value* id = command.is_object() ? command.find("id") : nullptr;
        return id != nullptr && id->is_integer() ? *id : Value(nullptr);
    } catch (const std::exception&) {
        return nullptr;
    }
}

KnobCommit read_commit(const Value& commit) {
    const auto number = [&](std::string_view key) {
        const Value* value = commit.find(key);
        if (value == nullptr || !value->is_number()) {
            throw EngineError(error::kState, "a commit needs a numeric '" + std::string(key) + "'");
        }
        return value->as_number();
    };
    const auto text = [&](std::string_view key) -> const std::string& {
        const Value* value = commit.find(key);
        if (value == nullptr || !value->is_string()) {
            throw EngineError(error::kState, "a commit needs a string '" + std::string(key) + "'");
        }
        return value->as_string();
    };
    KnobCommit parsed;
    parsed.apply_at_s = number("apply_at_s");
    parsed.target_id = text("target_id");
    parsed.knob_id = text("knob_id");
    parsed.apply_boundary = text("apply_boundary");
    parsed.source_instance_id = text("source_instance_id");
    const Value* value = commit.find("value");
    if (value == nullptr) {
        throw EngineError(error::kState, "a commit needs a 'value'");
    }
    parsed.value = *value;
    return parsed;
}

struct Reply {
    Value message;
    bool close = false;
};

Reply handle(const Value& command, SimulationEngine& engine, const RunInfo& info,
             const std::filesystem::path& out_dir) {
    if (!command.is_object()) {
        throw EngineError(error::kState, "a command must be a JSON object");
    }
    const Value* id = command.find("id");
    if (id != nullptr && !id->is_integer()) {
        throw EngineError(error::kState, "'id' must be an integer");
    }
    const Value* name = command.find("command");
    if (name == nullptr || !name->is_string()) {
        throw EngineError(error::kState, "a command needs a string 'command'");
    }
    const std::string& verb = name->as_string();

    if (verb == "step_until") {
        const Value* target = command.find("target_time_s");
        if (target == nullptr || !target->is_number()) {
            throw EngineError(error::kState, "step_until needs a numeric 'target_time_s'");
        }
        engine.run_until(target->as_number());
        return {accepted(id, Value::object_of({{"sim_time_s", engine.sim_time_s()},
                                              {"finished", engine.finished()}}))};
    }
    if (verb == "snapshot") {
        const Value* targets = command.find("target_ids");
        if (targets == nullptr || !targets->is_array()) {
            throw EngineError(error::kState, "snapshot needs an array 'target_ids'");
        }
        Value views = Value::object();
        for (const Value& target : targets->as_array()) {
            if (!target.is_string()) {
                throw EngineError(error::kState, "every entry of 'target_ids' must be a string");
            }
            Value snapshot = engine.snapshot(target.as_string());
            views.set(target.as_string(), std::move(snapshot));
        }
        return {accepted(id, Value::object_of(
                                {{"sim_time_s", engine.sim_time_s()}, {"views", std::move(views)}}))};
    }
    if (verb == "apply_knob") {
        const Value* commit = command.find("commit");
        if (commit == nullptr || !commit->is_object()) {
            throw EngineError(error::kState, "apply_knob needs an object 'commit'");
        }
        const CommitResult result = engine.apply_knob(read_commit(*commit));
        return {accepted(id, Value::object_of({{"applied", result.applied},
                                              {"effective_at_s", result.effective_at_s},
                                              {"sim_time_s", engine.sim_time_s()}}))};
    }
    if (verb == "collect") {
        const std::string result_path = write_run_result(out_dir, engine, info);
        return {accepted(id, Value::object_of({{"result_path", result_path},
                                              {"sim_time_s", engine.sim_time_s()},
                                              {"finished", engine.finished()}}))};
    }
    if (verb == "close") {
        return {accepted(id, Value::object()), true};
    }
    throw EngineError(error::kState, "unknown command '" + verb + "'",
                      Value::object_of({{"command", verb},
                                        {"known_commands",
                                         Value::parse(R"(["step_until", "snapshot", "apply_knob", "collect", "close"])")}}));
}

}  // namespace

std::string write_run_result(const std::filesystem::path& out_dir, const SimulationEngine& engine,
                             const RunInfo& info) {
    Value result = engine.collect();
    Value warnings = Value::array();
    if (!has_ns3()) {
        warnings.push_back(scaffold_warning());
    }
    Value envelope = Value::object_of({
        {"format", kResultFormat},
        {"engine",
         Value::object_of({
             {"engine_version", kEngineVersion},
             {"engine_capability_api", kEngineCapabilityApi},
             {"ns3_baseline_id", kNs3BaselineId},
             {"cpu_arch", native_cpu_arch()},
             {"runtime", runtime_name()},
         })},
        {"build_plan_digest", info.build_plan_digest},
        {"seed", info.seed},
        {"warnings", std::move(warnings)},
        {"packet_trace", nullptr},
    });
    for (const auto& [key, value] : result.as_object()) {
        envelope.set(key, value);
    }
    const std::string name(kResultFileName);
    write_atomically(out_dir / name, json::canonical(envelope) + "\n");
    return name;
}

int serve(std::istream& input, std::ostream& output, SimulationEngine& engine, const RunInfo& info,
          const std::filesystem::path& out_dir) {
    const Value greeting = Value::object_of({
        {"event", "ready"},
        {"protocol", kProtocol},
        {"engine_capability_api", kEngineCapabilityApi},
        {"runtime", runtime_name()},
        {"build_plan_digest", info.build_plan_digest},
        {"seed", info.seed},
        {"sim_time_s", engine.sim_time_s()},
        {"duration_s", engine.duration_s()},
    });
    output << json::canonical(greeting) << "\n" << std::flush;

    std::string line;
    while (std::getline(input, line)) {
        if (line.find_first_not_of(" \t\r") == std::string::npos) {
            continue;
        }
        Value response;
        bool close = false;
        try {
            const Reply reply = handle(Value::parse(line), engine, info, out_dir);
            response = std::move(reply.message);
            close = reply.close;
        } catch (const json::ParseError& parse_error) {
            response = refusal(Value(nullptr), EngineError(error::kState,
                                                    std::string("command line is not valid JSON: ") +
                                                        parse_error.what()));
        } catch (const EngineError& engine_error) {
            // A refused command never stops the session: it is answered and the next one is read.
            response = refusal(id_of(line), engine_error);
        } catch (const std::exception& unexpected) {
            response = refusal(id_of(line), EngineError(error::kInternal,
                                                        std::string("malformed command: ") +
                                                            unexpected.what()));
        }
        try {
            output << json::canonical(response) << "\n" << std::flush;
        } catch (const std::exception& serializing) {
            // Never leave a command without an answer, whatever went wrong building it.
            output << json::canonical(refusal(id_of(line), EngineError(error::kInternal,
                                                                    std::string("cannot serialize the answer: ") +
                                                                        serializing.what())))
                   << "\n"
                   << std::flush;
        }
        if (close) {
            return 0;
        }
    }
    return 0;  // end of input: the client is gone and nothing further is written
}

}  // namespace wsim::engine::control
