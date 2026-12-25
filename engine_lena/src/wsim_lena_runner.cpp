// wsim_lena_runner.cpp — wsim-lena-runner, the engine of ns-3 with the 5G-LENA module.
//
// The platform starts the runner for one run and speaks the control protocol to it, one JSON
// object per line on its standard input and output (protocol.hpp):
//
//     wsim-lena-runner --serve --work-dir /work --seed <uint64>
//     wsim-lena-runner --print-manifest
//
// In --serve the runner reads its inputs from <work-dir>/in and writes everything it reports to
// <work-dir>/out. In a container <work-dir> is /work, where the platform mounts the run's
// directory; started directly, it is a directory on the host. --print-manifest writes the
// engine's Engine Capability Manifest to standard output and exits.
//
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include "manifest.hpp"
#include "protocol.hpp"
#include "runner.hpp"


namespace {

using wsim_lena::EngineError;
using wsim_lena::Json;
using wsim_lena::JsonError;

constexpr char kUsage[] =
    "usage: wsim-lena-runner --serve --work-dir <directory> --seed <uint64>\n"
    "       wsim-lena-runner --print-manifest\n";

/// The options the runner was started with.
struct Options {
  bool serve = false;
  bool print_manifest = false;
  std::string work_dir;
  std::uint64_t seed = 0;
  bool valid = false;
};

Options parse(int argc, char** argv) {
  Options options;
  bool seed_given = false;
  for (int index = 1; index < argc; ++index) {
    const std::string option = argv[index];
    const bool has_value = index + 1 < argc;
    if (option == "--serve") {
      options.serve = true;
    } else if (option == "--print-manifest") {
      options.print_manifest = true;
    } else if (option == "--work-dir" && has_value) {
      options.work_dir = argv[++index];
    } else if (option == "--seed" && has_value) {
      const std::string value = argv[++index];
      char* end = nullptr;
      options.seed = std::strtoull(value.c_str(), &end, 10);
      seed_given = end != value.c_str() && *end == '\0';
    } else {
      return options;  // an unknown option, or one without its value
    }
  }
  options.valid = options.print_manifest ||
                  (options.serve && seed_given && !options.work_dir.empty());
  return options;
}

/// The number of the request an answer belongs to, or -1 when the request does not say.
std::int64_t request_id(const Json& request) {
  const Json* id = request.is_object() ? request.find("req_id") : nullptr;
  return id != nullptr && id->is_number() ? id->as_integer() : -1;
}

}  // namespace

int main(int argc, char** argv) {
  const Options options = parse(argc, argv);
  if (!options.valid) {
    std::fputs(kUsage, stderr);
    return 64;
  }
  if (options.print_manifest) {
    std::fputs(wsim_lena::manifest::capability_manifest(WSIM_CPU_ARCH, WSIM_LENA_VERSION).dump().c_str(),
               stdout);
    std::fputc('\n', stdout);
    return 0;
  }

  wsim_lena::Runner runner(options.work_dir, options.seed, argc > 0 ? argv[0] : "", WSIM_CPU_ARCH,
                           WSIM_LENA_VERSION);
  std::string line;
  while (wsim_lena::read_line(stdin, line)) {
    if (line.find_first_not_of(" \t\r") == std::string::npos) {
      continue;  // an empty line is not a request
    }
    Json request;
    std::int64_t id = -1;
    try {
      request = Json::parse(line);
      id = request_id(request);
      const Json answer = wsim_lena::make_answer(id, runner.handle(request));
      wsim_lena::write_frame(stdout, answer);
    } catch (const EngineError& error) {
      wsim_lena::write_frame(stdout,
                             wsim_lena::make_refusal(id, error.code(), error.what(), error.details()));
    } catch (const JsonError& error) {
      wsim_lena::write_frame(stdout, wsim_lena::make_refusal(
                                         id, wsim_lena::error_code::kSchemaValidation, error.what()));
    } catch (const std::exception& error) {
      wsim_lena::write_frame(stdout, wsim_lena::make_refusal(
                                         id, wsim_lena::error_code::kExecution, error.what()));
    }
    if (runner.stopping()) {
      break;
    }
  }
  runner.release();
  return 0;
}
