// jam.wideband.v1: radiates across the whole band of its Radio Interface with a duty cycle.
#include <cmath>
#include <optional>

#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

constexpr double kDefaultDutyCycle = 1.0;
constexpr double kDefaultPeriodS = 0.001;

class WidebandJammer final : public TaggedModel, public Waveform {
  public:
    explicit WidebandJammer(const json::Value& params)
        : TaggedModel("jam.wideband.v1"),
          duty_cycle_(params.find("duty_cycle") != nullptr
                          ? params.at("duty_cycle").as_number()
                          : kDefaultDutyCycle),
          period_s_(params.find("period_s") != nullptr ? params.at("period_s").as_number()
                                                       : kDefaultPeriodS) {}

    bool is_radiating(double time_s, double start_s, std::optional<double> stop_s) const override {
        if (time_s < start_s || (stop_s.has_value() && time_s >= *stop_s)) {
            return false;
        }
        if (duty_cycle_ >= 1.0) {
            return true;
        }
        const double phase = std::fmod((time_s - start_s) / period_s_, 1.0);
        return phase < duty_cycle_;
    }

  private:
    double duty_cycle_;
    double period_s_;
};

constexpr std::string_view kSchema = R"JSON({
  "type": "object",
  "properties": {
    "duty_cycle": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    "period_s": {"type": "number", "exclusiveMinimum": 0.0}
  },
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered, "jam.wideband.v1", PrimitiveCategory::Jammer, WidebandJammer,
                      kSchema);

}  // namespace
}  // namespace wsim::engine::primitives
