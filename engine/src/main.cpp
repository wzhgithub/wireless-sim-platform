// wsim_engine: command-line entry point of the Simulation Engine.
//
//   wsim_engine --export-manifest [--cpu-arch <arch>] [--out <path>]
//   wsim_engine --export-ir-contracts
//   wsim_engine --run --plan <build_plan.json> --seed <int> --out-dir <dir> [--ir-dir <dir>]
//              [--serve]
//   wsim_engine --version | --help
//
// Exit codes: 0 success, 1 the engine refused or failed a request (a JSON error object is
// printed on stderr), 2 the command line itself is wrong.
#include <cstdint>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <string>
#include <string_view>

#include "build_info.hpp"
#include "capability_manifest.hpp"
#include "control.hpp"
#include "errors.hpp"
#include "ir_decoders.hpp"
#include "ir_readers.hpp"
#include "model_factory.hpp"
#include "scenario.hpp"

namespace {

using wsim::engine::EngineError;
using wsim::engine::json::Value;

constexpr std::string_view kUsage = R"(wsim_engine — Simulation Engine of the wireless simulation platform

Usage:
  wsim_engine --export-manifest [--cpu-arch <arch>] [--out <path>]
      Print the Engine Capability Manifest of this build (to stdout, or to <path>).
      --cpu-arch records a target other than the native platform (cross-built images).

  wsim_engine --export-ir-contracts
      Print the Materialized IR column contracts this build reads, as JSON.

  wsim_engine --run --plan <build_plan.json> --seed <int> --out-dir <dir> [--ir-dir <dir>] [--serve]
      Execute one BuildPlan.
        --ir-dir   directory holding ir_map.json and the Materialized IR files it lists
        --serve    do not run to completion: read JSON-line control commands from stdin and
                   answer each one on stdout until a "close" command or end of input

  wsim_engine --version   Print build information as JSON.
  wsim_engine --help      Print this text.

Exit codes: 0 success, 1 request refused or failed, 2 invalid command line.
)";

/// Command line after validation; exactly one action is set.
struct CommandLine {
    enum class Action { ExportManifest, ExportIrContracts, Run, Version, Help } action = Action::Help;
    std::string cpu_arch;
    std::filesystem::path manifest_out;
    std::filesystem::path plan_path;
    std::filesystem::path ir_dir;
    std::filesystem::path out_dir;
    std::int64_t seed = 0;
    bool serve = false;
};

class UsageError : public std::runtime_error {
  public:
    using std::runtime_error::runtime_error;
};

bool is_integer(std::string_view text) {
    if (text.empty()) {
        return false;
    }
    std::size_t start = text.front() == '-' ? 1 : 0;
    if (start == text.size()) {
        return false;
    }
    for (std::size_t index = start; index < text.size(); ++index) {
        if (text[index] < '0' || text[index] > '9') {
            return false;
        }
    }
    return true;
}

CommandLine parse(int argc, char** argv) {
    CommandLine command_line;
    int actions = 0;
    auto flag = [&](CommandLine::Action action) {
        command_line.action = action;
        ++actions;
    };
    auto value = [&](int& index) -> std::string {
        if (index + 1 >= argc) {
            throw UsageError("option '" + std::string(argv[index]) + "' needs a value");
        }
        return argv[++index];
    };
    for (int index = 1; index < argc; ++index) {
        const std::string_view option = argv[index];
        if (option == "--export-manifest") {
            flag(CommandLine::Action::ExportManifest);
        } else if (option == "--cpu-arch") {
            command_line.cpu_arch = value(index);
        } else if (option == "--out") {
            command_line.manifest_out = value(index);
        } else if (option == "--export-ir-contracts") {
            flag(CommandLine::Action::ExportIrContracts);
        } else if (option == "--run") {
            flag(CommandLine::Action::Run);
        } else if (option == "--plan") {
            command_line.plan_path = value(index);
        } else if (option == "--seed") {
            const std::string seed = value(index);
            if (!is_integer(seed)) {
                throw UsageError("--seed needs an integer, found '" + seed + "'");
            }
            try {
                command_line.seed = std::stoll(seed);
            } catch (const std::out_of_range&) {
                throw UsageError("--seed does not fit in a 64-bit integer: '" + seed + "'");
            }
        } else if (option == "--out-dir") {
            command_line.out_dir = value(index);
        } else if (option == "--ir-dir") {
            command_line.ir_dir = value(index);
        } else if (option == "--serve") {
            command_line.serve = true;
        } else if (option == "--version") {
            flag(CommandLine::Action::Version);
        } else if (option == "--help" || option == "-h") {
            flag(CommandLine::Action::Help);
        } else {
            throw UsageError("unknown option '" + std::string(option) + "'");
        }
    }
    if (actions == 0) {
        throw UsageError("no action given; use --export-manifest, --export-ir-contracts, --run, --version or --help");
    }
    if (actions > 1) {
        throw UsageError("give exactly one of --export-manifest, --export-ir-contracts, --run, --version or --help");
    }
    if (command_line.action == CommandLine::Action::Run) {
        if (command_line.plan_path.empty() || command_line.out_dir.empty()) {
            throw UsageError("--run needs --plan <path> and --out-dir <path>");
        }
    }
    return command_line;
}

int export_manifest(const CommandLine& command_line) {
    const wsim::engine::ModelFactory factory;
    const Value manifest = wsim::engine::export_capability_manifest(
        factory, command_line.cpu_arch.empty() ? wsim::engine::native_cpu_arch()
                                               : command_line.cpu_arch);
    const std::string text = wsim::engine::json::pretty(manifest) + "\n";
    if (command_line.manifest_out.empty()) {
        std::cout << text;
    } else {
        std::ofstream out(command_line.manifest_out, std::ios::binary);
        if (!out) {
            throw EngineError(wsim::engine::engine_error_code::kValidation,
                              "cannot write the manifest to '" +
                                  command_line.manifest_out.string() + "'");
        }
        out << text;
        out.close();
        if (!out) {
            throw EngineError(wsim::engine::engine_error_code::kValidation,
                              "writing the manifest to '" + command_line.manifest_out.string() +
                                  "' failed");
        }
    }
    return 0;
}

/// Read and parse a JSON file, reporting a malformed file as an engine error.
Value read_json_file(const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        throw EngineError(wsim::engine::engine_error_code::kValidation,
                          "cannot open '" + path.string() + "'",
                          Value::object_of({{"path", path.string()}}));
    }
    const std::string text{std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
    try {
        return Value::parse(text);
    } catch (const wsim::engine::json::ParseError& parse_error) {
        throw EngineError(wsim::engine::engine_error_code::kValidation,
                          "'" + path.string() + "' is not valid JSON: " + parse_error.what(),
                          Value::object_of({{"path", path.string()},
                                            {"offset", static_cast<std::int64_t>(parse_error.offset())}}));
    }
}

int run(const CommandLine& command_line) {
    using wsim::engine::BuiltScenario;
    using wsim::engine::IrStore;
    using wsim::engine::ModelFactory;
    using wsim::engine::SimulationEngine;

    const std::filesystem::path plan_path = std::filesystem::absolute(command_line.plan_path);
    const Value plan = read_json_file(plan_path);
    const std::filesystem::path out_dir = std::filesystem::absolute(command_line.out_dir);
    std::filesystem::create_directories(out_dir);

    // Materialized IR: verified against its digests and decoded before the plan is resolved.
    std::unique_ptr<IrStore> artifacts;
    if (!command_line.ir_dir.empty()) {
        artifacts = std::make_unique<IrStore>(IrStore::load(
            std::filesystem::absolute(command_line.ir_dir), wsim::engine::make_parquet_ir_decoder().get()));
    }

    const BuiltScenario scenario = BuiltScenario::build(plan, artifacts.get(), ModelFactory());
    std::unique_ptr<SimulationEngine> engine =
        SimulationEngine::build(scenario, command_line.seed);
    const wsim::engine::control::RunInfo info{wsim::engine::json::Value(plan).at("build_plan_digest").as_string(),
                                              command_line.seed};

    if (command_line.serve) {
        return wsim::engine::control::serve(std::cin, std::cout, *engine, info, out_dir);
    }
    engine->run_until(scenario.duration_s());
    wsim::engine::control::write_run_result(out_dir, *engine, info);
    return 0;
}

int print_version() {
    const Value version = Value::object_of({
        {"engine", "wsim_engine"},
        {"engine_version", wsim::engine::kEngineVersion},
        {"engine_capability_api", wsim::engine::kEngineCapabilityApi},
        {"ns3_baseline_id", wsim::engine::kNs3BaselineId},
        {"runtime", wsim::engine::runtime_name()},
        {"ns3_linked", wsim::engine::has_ns3()},
        {"parquet_ir", wsim::engine::has_parquet()},
        {"native_cpu_arch", wsim::engine::native_cpu_arch()},
    });
    std::cout << wsim::engine::json::canonical(version) << "\n";
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    using Action = CommandLine::Action;
    using wsim::engine::EngineError;
    const Value internal_error = Value::object_of(
        {{"error",
          Value::object_of({{"code", wsim::engine::engine_error_code::kInternal},
                            {"message", "the engine failed unexpectedly"}})}});
    try {
        const CommandLine command_line = parse(argc, argv);
        switch (command_line.action) {
            case Action::ExportManifest:
                return export_manifest(command_line);
            case Action::ExportIrContracts:
                std::cout << wsim::engine::json::canonical(wsim::engine::export_ir_contracts()) << "\n";
                return 0;
            case Action::Run:
                return run(command_line);
            case Action::Version:
                return print_version();
            case Action::Help:
                std::cout << kUsage;
                return 0;
        }
    } catch (const UsageError& error) {
        std::cerr << "wsim_engine: " << error.what() << "\nRun 'wsim_engine --help' for usage.\n";
        return 2;
    } catch (const EngineError& error) {
        std::cerr << wsim::engine::json::canonical(Value::object_of({{"error", error.to_json()}}))
                  << "\n";
        return 1;
    } catch (const std::filesystem::filesystem_error& error) {
        std::cerr << wsim::engine::json::canonical(Value::object_of(
                      {{"error",
                        Value::object_of({{"code", wsim::engine::engine_error_code::kValidation},
                                          {"message", std::string("filesystem error: ") + error.what()},
                                          {"details", Value::object_of({{"path", error.path1().string()}})}})}}))
                  << "\n";
        return 1;
    } catch (const std::exception& error) {
        std::cerr << wsim::engine::json::canonical(
                        Value::object_of({{"error",
                                          Value::object_of({{"code", wsim::engine::engine_error_code::kInternal},
                                                            {"message", error.what()}})}}))
                  << "\n";
        return 1;
    }
}
