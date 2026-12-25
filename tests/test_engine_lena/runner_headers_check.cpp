// runner_headers_check.cpp — exercises the parts of wsim-lena-runner that need no ns-3.
//
// The Python tests compile this file and read what it writes with the platform's own readers. It
// covers the engine's JSON, its SHA-256 and its Parquet writer, which are the parts of the runner
// that decide whether the platform can trust a word of what the engine says.

#include <cstdio>
#include <exception>
#include <string>

#include "canonical_traces.hpp"
#include "parquet_writer.hpp"
#include "protocol.hpp"
#include "sha256.hpp"

int main(int, char** argv) {
  using namespace wsim_lena;
  using parquet::Value;
  const std::string directory = argv[1];
  try {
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
  } catch (const std::exception& error) {
    std::fprintf(stderr, "%s\n", error.what());
    return 1;
  }
  return 0;
}
