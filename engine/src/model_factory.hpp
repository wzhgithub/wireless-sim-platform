// ModelFactory: the engine's registry of Engine Primitives (ADR-0008).
//
// A primitive is registered once, in the translation unit that implements it, and everything
// else follows from the registry: the Engine Capability Manifest is exported from it, model
// slots in a BuildPlan are resolved against it, and parameters are checked against the very
// schema the manifest publishes. Adding a primitive therefore means adding one registration
// (`WSIM_ENGINE_PRIMITIVE`); `main.cpp` and the runtime need no per-primitive dispatch.
//
// The registry is a catalogue of *types*, immutable once the program has started. Every model it
// builds is a fresh object owned by the run that asked for it, so no mutable state is shared
// between simulation runs (AGENTS.md rule 4).
#pragma once

#include <array>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "errors.hpp"
#include "json.hpp"
#include "models.hpp"

namespace wsim::engine {

enum class PrimitiveCategory : std::uint8_t { Mac, Phy, Channel, Antenna, Mobility, Traffic, Jammer, Fault };

/// Every category, in the order the frozen `PrimitiveCategory` enum lists them.
constexpr std::array<PrimitiveCategory, 8> kPrimitiveCategories{
    PrimitiveCategory::Mac,     PrimitiveCategory::Phy,      PrimitiveCategory::Channel,
    PrimitiveCategory::Antenna, PrimitiveCategory::Mobility, PrimitiveCategory::Traffic,
    PrimitiveCategory::Jammer,  PrimitiveCategory::Fault,
};

/// The frozen enum spelling (`"mac"`, `"channel"`, ...).
std::string_view primitive_category_name(PrimitiveCategory category);
std::optional<PrimitiveCategory> primitive_category_from_name(std::string_view name);

/// Builds a model from the validated `{type, version, params}` slot of a BuildPlan.
using ModelConstructor = std::unique_ptr<EngineModel> (*)(const json::Value& params);

struct PrimitiveSpec {
    std::string primitive_id;
    std::string version;
    PrimitiveCategory category;
    /// JSON Schema every `params` object must satisfy before the constructor runs.
    json::Value params_json_schema;
    ModelConstructor construct;

    bool operator==(const PrimitiveSpec& other) const;
};

/// Thrown when a primitive is registered twice with conflicting definitions.
class DuplicatePrimitiveError : public std::runtime_error {
  public:
    using std::runtime_error::runtime_error;
};

/// An ordered catalogue of primitives, keyed by `(primitive_id, version)`.
class PrimitiveRegistry {
  public:
    /// Register a primitive. Registering the same definition again is a no-op; a different
    /// definition under the same `(primitive_id, version)` throws `DuplicatePrimitiveError`.
    PrimitiveRegistry& add(PrimitiveSpec spec);

    std::size_t size() const noexcept { return primitives_.size(); }
    const PrimitiveSpec* find(std::string_view primitive_id, std::string_view version) const;
    /// Every primitive sorted by `(primitive_id, version)`.
    std::vector<const PrimitiveSpec*> all() const;

    /// The primitives compiled into this engine build. Call after static initialization.
    static const PrimitiveRegistry& builtins();

  private:
    std::map<std::pair<std::string, std::string>, PrimitiveSpec> primitives_;
};

/// Adds `spec` to the built-in registry; used by `WSIM_ENGINE_PRIMITIVE`
/// (primitives/primitive_support.hpp).
bool register_builtin_primitive(PrimitiveSpec spec);

/// Resolves `{type, version, params}` model slots to primitive instances.
class ModelFactory {
  public:
    explicit ModelFactory(const PrimitiveRegistry& registry = PrimitiveRegistry::builtins())
        : registry_(&registry) {}

    const PrimitiveRegistry& registry() const noexcept { return *registry_; }

    bool provides(std::string_view primitive_id, std::string_view version) const {
        return registry_->find(primitive_id, version) != nullptr;
    }

    /// The definition of a registered primitive.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` when no such primitive is registered.
    const PrimitiveSpec& require(std::string_view primitive_id, std::string_view version) const;

    /// Check `params` against the primitive's published schema, then build the model.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` for an unknown primitive or invalid params.
    std::unique_ptr<EngineModel> create(std::string_view primitive_id, std::string_view version,
                                        const json::Value& params) const;

  private:
    const PrimitiveRegistry* registry_;
};

/// `dynamic_cast` to a role interface, failing closed when the primitive does not fulfill it.
/// @throws EngineError `ENGINE_INTERNAL_ERROR` (a registered primitive lacks its category's role).
template <typename Role>
Role& as_role(EngineModel& model) {
    Role* role = dynamic_cast<Role*>(&model);
    if (role == nullptr) {
        throw EngineError(engine_error_code::kInternal,
                          "primitive '" + std::string(model.primitive_id()) + "' is registered but"
                          " does not implement the role its category requires");
    }
    return *role;
}

}  // namespace wsim::engine
