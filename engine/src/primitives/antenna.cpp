// ant.isotropic.v1: 0 dBi in every direction.
#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

class IsotropicAntenna final : public TaggedModel, public AntennaGain {
  public:
    explicit IsotropicAntenna(const json::Value& /* params */) : TaggedModel("ant.isotropic.v1") {}

    double gain_db(double /* theta_deg */, double /* phi_deg */) const noexcept override {
        return 0.0;
    }
};

constexpr std::string_view kSchema = R"JSON({
  "type": "object",
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered, "ant.isotropic.v1", PrimitiveCategory::Antenna, IsotropicAntenna,
                      kSchema);

}  // namespace
}  // namespace wsim::engine::primitives
