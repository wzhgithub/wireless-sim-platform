// Shared plumbing of the built-in Engine Primitives.
#pragma once

#include <memory>
#include <string>
#include <string_view>

#include "json.hpp"
#include "model_factory.hpp"

namespace wsim::engine::primitives {

/// Schema version of every primitive shipped with this engine baseline.
inline constexpr std::string_view kVersion = "1.0.0";

/// Gives a model the `primitive_id` it was registered under and the shared schema version.
/// `primitive_id` must have static storage (a string literal).
class TaggedModel : public EngineModel {
  public:
    explicit TaggedModel(std::string_view primitive_id) : primitive_id_(primitive_id) {}

    std::string_view primitive_id() const noexcept override { return primitive_id_; }
    std::string_view version() const noexcept override { return kVersion; }

  private:
    std::string_view primitive_id_;
};

/// Registers `Model` under `(id, primitives::kVersion)` in the category `Category`. `Model` must
/// have a constructor taking the validated `params` object.
template <PrimitiveCategory Category, typename Model>
bool register_primitive(std::string_view id, std::string_view schema_text) {
    return register_builtin_primitive(PrimitiveSpec{
        std::string(id),
        std::string(kVersion),
        Category,
        json::Value::parse(schema_text),
        [](const json::Value& params) -> std::unique_ptr<EngineModel> {
            return std::make_unique<Model>(params);
        },
    });
}

}  // namespace wsim::engine::primitives

/// Define and register a built-in primitive in one statement:
///
///     WSIM_ENGINE_PRIMITIVE(registered, "ant.isotropic.v1", PrimitiveCategory::Antenna,
///                           IsotropicAntenna, kSchema);
///
/// Adding a primitive is adding one such statement in its own translation unit: nothing in
/// `main.cpp`, the manifest exporter or the runtime has to change. Place it next to the model
/// class, inside that unit's anonymous namespace.
#define WSIM_ENGINE_PRIMITIVE(variable, id, category, model_class, schema_text)               \
    const bool variable = wsim::engine::primitives::register_primitive<category, model_class>( \
        id, schema_text)
