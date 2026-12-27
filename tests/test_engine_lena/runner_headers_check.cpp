// runner_headers_check.cpp — exercises the parts of wsim-lena-runner that need no ns-3.
//
// The Python tests compile this file and check what it does. Started with a directory, it writes
// the three traces of a run there, for the platform's own readers to read back; that covers the
// engine's Parquet writer, which decides whether the platform can read what the engine says.
// Started with the argument "units", it prints ``name=value`` lines about its JSON, its greeting,
// its answer to 'capability', the parameters a run asks for, and the conversion of an SINR, for the
// tests to compare.

#include <cmath>
#include <cstdio>
#include <cstdint>
#include <exception>
#include <limits>
#include <string>

#include "canonical_traces.hpp"
#include "manifest.hpp"
#include "parquet_writer.hpp"
#include "protocol.hpp"
#include "run_parameters.hpp"
#include "sha256.hpp"
#include "sinr.hpp"

namespace {

using wsim_lena::EngineError;
using wsim_lena::Json;
using wsim_lena::JsonError;
using wsim_lena::RunParameters;

/// Write ``name=value`` for each check of the engine's arithmetic and reading.
int units() {
  // An integer is kept exactly, whatever its size within 64 bits, and written back as it came.
  const Json numbers = Json::parse(
      R"({"plus_one": 9007199254740993, "signed_max": 9223372036854775807,)"
      R"( "unsigned_max": 18446744073709551615, "negative": -9007199254740993,)"
      R"( "least": -9223372036854775808, "time": 1.5, "small": 42, "exponent": 1e5, "tiny": 1e-3,)"
      R"( "zero_fraction": 3.0, "beyond": 123456789012345678901234567890})");
  for (const char* name :
       {"plus_one", "signed_max", "unsigned_max", "negative", "least", "time", "small", "exponent",
        "tiny", "zero_fraction", "beyond"}) {
    std::printf("number_%s=%s\n", name, numbers.find(name)->dump().c_str());
  }
  std::printf("number_%s=%s\n", "plus_one_is_integer",
              numbers.find("plus_one")->is_integer() ? "yes" : "no");
  std::printf("number_%s=%s\n", "time_is_integer",
              numbers.find("time")->is_integer() ? "yes" : "no");
  std::printf("number_%s=%s\n", "beyond_is_integer",
              numbers.find("beyond")->is_integer() ? "yes" : "no");
  std::printf("number_%s=%s\n", "small_as_double", std::to_string(numbers.find("small")->as_number()).c_str());
  std::printf("number_%s=%lld\n", "least_as_integer",
              static_cast<long long>(numbers.find("least")->as_integer()));

  // The greeting: the seed is compared as the exact integer it is.
  const std::uint64_t seed = 18446744073709551615ULL;  // 2^64 - 1
  auto request = [](const std::string& seed_text, const char* version = "2.0") {
    return std::string("{\"protocol_version\": \"") + version +
           "\", \"run_id\": \"r\", \"seed\": " + seed_text + "}";
  };
  auto verdict = [&](const std::string& text, std::uint64_t started_with) -> std::string {
    try {
      wsim_lena::check_greeting(Json::parse(text), started_with);
      return "accepted";
    } catch (const EngineError& error) {
      return std::string("refused:") + error.code();
    }
  };
  std::printf("greeting_seed_exact=%s\n", verdict(request(std::to_string(seed)), seed).c_str());
  std::printf("greeting_seed_signed_limit=%s\n",
              verdict(request("9223372036854775808"), 9223372036854775808ULL).c_str());
  std::printf("greeting_seed_other=%s\n", verdict(request("18446744073709551614"), seed).c_str());
  std::printf("greeting_seed_fraction=%s\n", verdict(request("1.5"), seed).c_str());
  std::printf("greeting_seed_negative=%s\n", verdict(request("-1"), seed).c_str());
  std::printf("greeting_seed_missing=%s\n", verdict("{\"protocol_version\": \"2.0\"}", seed).c_str());
  std::printf("greeting_other_protocol=%s\n", verdict(request(std::to_string(seed), "1.0"), seed).c_str());
  Json answer = Json::object();
  answer.set("seed", seed);
  std::printf("greeting_answer=%s\n", answer.dump().c_str());

  // The answer to 'capability', built with the statement the runner uses (runner.hpp): the Engine
  // Capability Manifest under 'manifest', beside 'req_id' and 'ok'. And the form the runner had
  // before its repair, the manifest as the whole answer, for the platform to refuse.
  const Json capability_answer =
      make_answer(2, Json::object().set("manifest", wsim_lena::manifest::capability_manifest(
                                                        "linux/amd64", "v5.4")));
  std::printf("capability_answer=%s\n", capability_answer.dump().c_str());
  const Json bare_manifest =
      make_answer(2, wsim_lena::manifest::capability_manifest("linux/amd64", "v5.4"));
  std::printf("bare_manifest_answer=%s\n", bare_manifest.dump().c_str());

  // What a run asks of the handover algorithm, as its scenario declares it.
  const RunParameters given = wsim_lena::read_run_parameters(
      Json::parse(R"({"params": {"scenario": "UMi", "scheduler": "PF", "hysteresis_db": 3.5,)"
                  R"( "time_to_trigger_s": 0.512, "handover_min_time_of_stay_s": 1.25}})"),
      RunParameters{});
  std::printf("a3_declared=%g,%g,%g,%s,%s\n", given.hysteresis_db, given.time_to_trigger_s,
              given.handover_min_time_of_stay_s, given.scenario.c_str(), given.scheduler.c_str());
  const RunParameters absent =
      wsim_lena::read_run_parameters(Json::parse(R"({"type": "prop.nr_38901.v1"})"), RunParameters{});
  std::printf("a3_absent=%g,%g,%g,%s,%s\n", absent.hysteresis_db, absent.time_to_trigger_s,
              absent.handover_min_time_of_stay_s, absent.scenario.c_str(), absent.scheduler.c_str());
  const RunParameters partly = wsim_lena::read_run_parameters(
      Json::parse(R"({"params": {"hysteresis_db": 0}})"), RunParameters{});
  std::printf("a3_partly=%g,%g\n", partly.hysteresis_db, partly.time_to_trigger_s);
  auto allowed = [](const char* params) -> std::string {
    try {
      wsim_lena::check_handover_values(wsim_lena::read_run_parameters(Json::parse(params), RunParameters{}));
      return "accepted";
    } catch (const EngineError& error) {
      return std::string("refused:") + error.code();
    } catch (const JsonError&) {
      return "refused:NOT_JSON";  // refused by the reader, before any parameter is looked at
    }
  };
  std::printf("a3_hysteresis_too_large=%s\n", allowed(R"({"params": {"hysteresis_db": 20}})").c_str());
  std::printf("a3_hysteresis_too_small=%s\n", allowed(R"({"params": {"hysteresis_db": -16}})").c_str());
  std::printf("a3_negative_time=%s\n", allowed(R"({"params": {"time_to_trigger_s": -1}})").c_str());
  std::printf("a3_not_a_number=%s\n", allowed(R"({"params": {"time_to_trigger_s": "soon"}})").c_str());
  std::printf("a3_not_a_finite_number=%s\n", allowed(R"({"params": {"hysteresis_db": 1e999}})").c_str());

  // The SINR of a transport block is a ratio of powers; the engine reports it in decibels.
  double decibels = 0.0;
  const double ratios[] = {100.0, 1.0, 0.1, 0.0, -1.0};
  for (double ratio : ratios) {
    if (wsim_lena::linear_sinr_to_db(ratio, decibels)) {
      std::printf("sinr_%g=%.10g\n", ratio, decibels);
    } else {
      std::printf("sinr_%g=no_value\n", ratio);
    }
  }
  std::printf("sinr_nan=%s\n", wsim_lena::linear_sinr_to_db(std::nan(""), decibels) ? "value" : "no_value");
  std::printf("sinr_infinite=%s\n", wsim_lena::linear_sinr_to_db(std::numeric_limits<double>::infinity(), decibels) ? "value" : "no_value");
  std::printf("sinr_largest=%s\n", wsim_lena::linear_sinr_to_db(std::numeric_limits<double>::max(), decibels) ? "value" : "no_value");
  return 0;
}

/// Write the three traces of a run into ``directory`` and print a few lines about JSON and SHA-256.
int traces(const std::string& directory) {
  using namespace wsim_lena;
  using parquet::Value;
  // JSON: keys sorted, every kind of value, and text that is not ASCII.
  std::printf("%s\n", Json::parse(R"({"b": [1, 2.5, null, true, "x"], "a": 0.1, "c": "é"})").dump().c_str());
  // Text that is not JSON is refused, not read as something else.
  bool refused = false;
  try {
    static_cast<void>(Json::parse("{\"a\": NaN}"));
  } catch (const JsonError&) {
    refused = true;
  }
  std::printf("%s\n", refused ? "refused" : "accepted");
  // The error envelope of a refusal.
  const Json refusal = make_refusal(7, error_code::kCapabilityMismatch, "no such knob", Json::object().set("knob_id", "x"));
  std::printf("%s\n", refusal.dump().c_str());
  std::printf("%s\n", sha256_hex("abc").c_str());

  parquet::Table packets(canonical::packet_columns());
  packets.append({std::string("f"), std::string("f#000001"), std::int32_t(0), std::string("f#000001.h0"),
                    std::int32_t(1), 0.1, std::string("a"), std::string("rf0"), std::string("b"),
                    std::string("rf0"), true, true, Value(), Value(), Value(), Value(), Value(), Value(),
                    std::string("")});
  packets.append({std::string("f"), std::string("f#000002"), std::int32_t(0), std::string("f#000002.h0"),
                    std::int32_t(1), 0.2, std::string("a"), std::string("rf0"), std::string("b"),
                    std::string("rf0"), false, false, -70.5, -100.25, -95.0, 20.0, 0.5,
                    std::string("LOW_SINR"), std::string("")});
  packets.write(directory + "/packet_trace.parquet", canonical::kPacketTraceArrowSchema,
                canonical::trace_metadata(canonical::kPacketTraceKind));

  parquet::Table events(canonical::event_columns());
  events.append({std::int64_t(0), 0.5, std::string("handover_start"), std::string("node:a"),
                   std::string(R"({"from":"g1","to":"g2"})")});
  events.append({std::int64_t(1), 1.5, std::string("knob_commit"), std::string("node:b"),
                   std::string("{}")});
  events.write(directory + "/event_trace.parquet", canonical::kEventTraceArrowSchema,
               canonical::trace_metadata(canonical::kEventTraceKind));

  parquet::Table blocks(canonical::prb_columns());
  blocks.append({std::int64_t(0), std::string("a"), std::string("uplink"), std::int64_t(0),
                   std::int64_t(4)});
  blocks.append({std::int64_t(1), std::string("b"), std::string("downlink"), std::int64_t(8),
                   std::int64_t(12)});
  blocks.write(directory + "/prb_trace.parquet", canonical::kPrbTraceArrowSchema,
               canonical::trace_metadata(canonical::kPrbTraceKind));
  std::printf("ok\n");
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 2) {
    std::fprintf(stderr, "usage: runner_headers_check <directory> | units\n");
    return 64;
  }
  try {
    return std::string(argv[1]) == "units" ? units() : traces(argv[1]);
  } catch (const std::exception& error) {
    std::fprintf(stderr, "%s\n", error.what());
    return 1;
  }
}
