// CHANNEL primitives: the propagation model of a scenario's environment.
//
// `prop.log_distance.v1` applies the log-distance power law. `prop.passthrough.v1` applies no
// loss of its own: the compiler requires it whenever a Radio Interface uses the
// MEASURED_LOSS_TRACE Channel Authority Mode, so that a measured trace stays the only loss
// authority on the link (ADR-0006).
#include <cmath>

#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

constexpr double kDefaultReferenceDistanceM = 1.0;

class LogDistancePropagation final : public TaggedModel, public PathLoss {
  public:
    explicit LogDistancePropagation(const json::Value& params)
        : TaggedModel("prop.log_distance.v1"),
          exponent_(params.at("exponent").as_number()),
          reference_distance_m_(params.find("reference_distance_m") != nullptr
                                    ? params.at("reference_distance_m").as_number()
                                    : kDefaultReferenceDistanceM) {}

    double path_loss_db(double distance_m, double /* frequency_hz */) const override {
        const double ratio = std::max(distance_m, reference_distance_m_) / reference_distance_m_;
        return 10.0 * exponent_ * std::log10(ratio);
    }

  private:
    double exponent_;
    double reference_distance_m_;
};

constexpr std::string_view kLogDistanceSchema = R"JSON({
  "type": "object",
  "properties": {
    "exponent": {"type": "number", "minimum": 1.0, "maximum": 6.0},
    "reference_distance_m": {"type": "number", "exclusiveMinimum": 0.0}
  },
  "required": ["exponent"],
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered_log_distance, "prop.log_distance.v1", PrimitiveCategory::Channel,
                      LogDistancePropagation, kLogDistanceSchema);

class PassthroughPropagation final : public TaggedModel, public PathLoss {
  public:
    explicit PassthroughPropagation(const json::Value& /* params */)
        : TaggedModel("prop.passthrough.v1") {}

    double path_loss_db(double /* distance_m */, double /* frequency_hz */) const override {
        return 0.0;
    }

    bool is_passthrough() const noexcept override { return true; }
};

constexpr std::string_view kPassthroughSchema = R"JSON({
  "type": "object",
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered_passthrough, "prop.passthrough.v1", PrimitiveCategory::Channel,
                      PassthroughPropagation, kPassthroughSchema);

}  // namespace
}  // namespace wsim::engine::primitives
