#include "model_factory.hpp"

#include <stdexcept>

#include "json_schema.hpp"

namespace wsim::engine {

namespace {

/// Storage of the built-in registry. A function-local static is initialized on first use, so the
/// order in which translation units run their `WSIM_ENGINE_PRIMITIVE` registrars never matters.
PrimitiveRegistry& builtin_storage() {
    static PrimitiveRegistry registry;
    return registry;
}

std::string label(std::string_view primitive_id, std::string_view version) {
    return std::string(primitive_id) + "@" + std::string(version);
}

}  // namespace

std::string_view primitive_category_name(PrimitiveCategory category) {
    switch (category) {
        case PrimitiveCategory::Mac:
            return "mac";
        case PrimitiveCategory::Phy:
            return "phy";
        case PrimitiveCategory::Channel:
            return "channel";
        case PrimitiveCategory::Antenna:
            return "antenna";
        case PrimitiveCategory::Mobility:
            return "mobility";
        case PrimitiveCategory::Traffic:
            return "traffic";
        case PrimitiveCategory::Jammer:
            return "jammer";
        case PrimitiveCategory::Fault:
            return "fault";
    }
    return "";
}

std::optional<PrimitiveCategory> primitive_category_from_name(std::string_view name) {
    for (const PrimitiveCategory category : kPrimitiveCategories) {
        if (primitive_category_name(category) == name) {
            return category;
        }
    }
    return std::nullopt;
}

bool PrimitiveSpec::operator==(const PrimitiveSpec& other) const {
    return primitive_id == other.primitive_id && version == other.version &&
           category == other.category && json::equal(params_json_schema, other.params_json_schema) &&
           construct == other.construct;
}

PrimitiveRegistry& PrimitiveRegistry::add(PrimitiveSpec spec) {
    if (spec.primitive_id.empty() || spec.version.empty()) {
        throw std::invalid_argument("a primitive needs a non-empty primitive_id and version");
    }
    if (spec.construct == nullptr) {
        throw std::invalid_argument("primitive '" + label(spec.primitive_id, spec.version) +
                                    "' is registered without a constructor");
    }
    const auto key = std::make_pair(spec.primitive_id, spec.version);
    const auto existing = primitives_.find(key);
    if (existing != primitives_.end()) {
        if (existing->second == spec) {
            return *this;  // the same definition registered twice
        }
        throw DuplicatePrimitiveError("primitive '" + label(spec.primitive_id, spec.version) +
                                      "' is already registered with a different definition");
    }
    primitives_.emplace(std::move(key), std::move(spec));
    return *this;
}

const PrimitiveSpec* PrimitiveRegistry::find(std::string_view primitive_id,
                                             std::string_view version) const {
    const auto found = primitives_.find(std::make_pair(std::string(primitive_id), std::string(version)));
    return found == primitives_.end() ? nullptr : &found->second;
}

std::vector<const PrimitiveSpec*> PrimitiveRegistry::all() const {
    std::vector<const PrimitiveSpec*> primitives;
    primitives.reserve(primitives_.size());
    for (const auto& [key, spec] : primitives_) {
        primitives.push_back(&spec);
    }
    return primitives;
}

const PrimitiveRegistry& PrimitiveRegistry::builtins() { return builtin_storage(); }

bool register_builtin_primitive(PrimitiveSpec spec) {
    builtin_storage().add(std::move(spec));
    return true;
}

const PrimitiveSpec& ModelFactory::require(std::string_view primitive_id,
                                           std::string_view version) const {
    const PrimitiveSpec* spec = registry_->find(primitive_id, version);
    if (spec == nullptr) {
        json::Value known = json::Value::array();
        for (const PrimitiveSpec* candidate : registry_->all()) {
            if (candidate->primitive_id == primitive_id) {
                known.push_back(candidate->version);
            }
        }
        json::Value details = json::Value::object();
        details.set("primitive_id", primitive_id);
        details.set("version", version);
        details.set("other_versions", std::move(known));
        throw EngineError(engine_error_code::kValidation,
                          "unknown engine primitive '" + label(primitive_id, version) + "'",
                          std::move(details));
    }
    return *spec;
}

std::unique_ptr<EngineModel> ModelFactory::create(std::string_view primitive_id,
                                                 std::string_view version,
                                                 const json::Value& params) const {
    const PrimitiveSpec& spec = require(primitive_id, version);
    if (!params.is_object()) {
        throw EngineError(engine_error_code::kValidation,
                          "params of engine primitive '" + label(primitive_id, version) +
                              "' must be a JSON object, found " +
                              std::string(params.is_null() ? "null" : "another type"),
                          json::Value::object_of(
                              {{"primitive_id", primitive_id}, {"version", version}}));
    }
    if (const auto violation = json_schema::validate(params, spec.params_json_schema)) {
        json::Value details = json::Value::object();
        details.set("primitive_id", primitive_id);
        details.set("version", version);
        details.set("violation", *violation);
        throw EngineError(engine_error_code::kValidation,
                          "params of engine primitive '" + label(primitive_id, version) +
                              "' failed their schema: " + *violation,
                          std::move(details));
    }
    return spec.construct(params);
}

}  // namespace wsim::engine
