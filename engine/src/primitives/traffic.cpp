// traffic.cbr.v1: constant bit rate, one packet every `1 / rate_pps` seconds.
#include <cstddef>
#include <cstdint>
#include <vector>

#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

/// Upper bound on the packets one flow may schedule, so a mistyped rate cannot exhaust memory.
constexpr std::size_t kMaxPacketsPerFlow = 1'000'000;

class CbrTraffic final : public TaggedModel, public PacketSchedule {
  public:
    explicit CbrTraffic(const json::Value& params)
        : TaggedModel("traffic.cbr.v1"),
          interval_s_(1.0 / params.at("rate_pps").as_number()) {}

    std::vector<double> packet_times_s(double start_s, double stop_s) const override {
        std::vector<double> times;
        for (std::size_t index = 0;; ++index) {
            const double time_s = start_s + static_cast<double>(index) * interval_s_;
            if (time_s >= stop_s) {
                return times;
            }
            if (times.size() == kMaxPacketsPerFlow) {
                throw EngineError(
                    engine_error_code::kValidation,
                    "traffic.cbr.v1 schedules more packets than the runtime supports",
                    json::Value::object_of(
                        {{"limit", static_cast<std::int64_t>(kMaxPacketsPerFlow)}}));
            }
            times.push_back(time_s);
        }
    }

  private:
    double interval_s_;
};

constexpr std::string_view kSchema = R"JSON({
  "type": "object",
  "properties": {"rate_pps": {"type": "number", "exclusiveMinimum": 0.0}},
  "required": ["rate_pps"],
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered, "traffic.cbr.v1", PrimitiveCategory::Traffic, CbrTraffic,
                      kSchema);

}  // namespace
}  // namespace wsim::engine::primitives
