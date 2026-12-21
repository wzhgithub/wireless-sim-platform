// A small JSON Schema checker for Engine Primitive parameter schemas.
//
// It implements the validation keywords the engine's own schemas use (type, enum, const,
// properties, required, additionalProperties, items, the numeric and length bounds, and the
// allOf / anyOf / oneOf / not combinators) with draft 2020-12 semantics. Unknown keywords are
// annotations and are ignored, as the specification requires. Format is not checked: it is an
// annotation by default and its availability would make results differ between machines.
#pragma once

#include <optional>
#include <string>

#include "json.hpp"

namespace wsim::engine::json_schema {

/// The first violation of `instance` against `schema`, prefixed by the location of the offending
/// value (`/exponent: expected a number, found a string`); `std::nullopt` when it is valid.
std::optional<std::string> validate(const json::Value& instance, const json::Value& schema);

}  // namespace wsim::engine::json_schema
