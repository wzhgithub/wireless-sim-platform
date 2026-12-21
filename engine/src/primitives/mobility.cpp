// mob.static.v1: a node stays at the position its HeterogeneousNodeSpec declares.
#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

class StaticMobility final : public TaggedModel, public Mobility {
  public:
    explicit StaticMobility(const json::Value& /* params */) : TaggedModel("mob.static.v1") {}

    bool is_static() const noexcept override { return true; }
};

constexpr std::string_view kSchema = R"JSON({
  "type": "object",
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered, "mob.static.v1", PrimitiveCategory::Mobility, StaticMobility,
                      kSchema);

}  // namespace
}  // namespace wsim::engine::primitives
