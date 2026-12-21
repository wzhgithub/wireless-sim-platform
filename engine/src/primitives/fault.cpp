// fault.permanent.v1: the targeted nodes are out of service for the whole run.
#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

class PermanentFault final : public TaggedModel, public FaultRule {
  public:
    explicit PermanentFault(const json::Value& /* params */) : TaggedModel("fault.permanent.v1") {}

    bool node_failed(double /* time_s */) const override { return true; }
};

constexpr std::string_view kSchema = R"JSON({
  "type": "object",
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered, "fault.permanent.v1", PrimitiveCategory::Fault, PermanentFault,
                      kSchema);

}  // namespace
}  // namespace wsim::engine::primitives
