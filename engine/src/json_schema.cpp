#include "json_schema.hpp"

#include <cmath>
#include <string_view>

namespace wsim::engine::json_schema {

namespace {

constexpr int kMaxDepth = 100;

bool is_integer(const json::Value& value) {
    if (value.is_integer()) {
        return true;
    }
    // JSON Schema counts a number with a zero fractional part as an integer.
    return value.is_number() && std::isfinite(value.as_number()) &&
           value.as_number() == std::floor(value.as_number());
}

std::string describe(const json::Value& value) {
    switch (value.type()) {
        case json::Value::Type::Null:
            return "null";
        case json::Value::Type::Boolean:
            return "a boolean";
        case json::Value::Type::Integer:
        case json::Value::Type::Number:
            return is_integer(value) ? "an integer" : "a number";
        case json::Value::Type::String:
            return "a string";
        case json::Value::Type::Array:
            return "an array";
        case json::Value::Type::Object:
            return "an object";
    }
    return "a value";
}

bool matches_type(const json::Value& value, std::string_view type) {
    if (type == "null") {
        return value.is_null();
    }
    if (type == "boolean") {
        return value.is_bool();
    }
    if (type == "integer") {
        return is_integer(value);
    }
    if (type == "number") {
        return value.is_number();
    }
    if (type == "string") {
        return value.is_string();
    }
    if (type == "array") {
        return value.is_array();
    }
    if (type == "object") {
        return value.is_object();
    }
    return false;
}

std::size_t code_point_length(const std::string& text) {
    std::size_t length = 0;
    for (const unsigned char byte : text) {
        if ((byte & 0xC0) != 0x80) {  // not a UTF-8 continuation byte
            ++length;
        }
    }
    return length;
}

/// The numeric bounds (`minimum`, `maximum` and their exclusive forms) of `schema`.
std::optional<std::string> check_number(const json::Value& value, const json::Value& schema,
                                        const std::string& path) {
    struct Bound {
        std::string_view keyword;
        std::string_view relation;
        bool inclusive;
        bool lower;
    };
    static constexpr Bound kBounds[] = {
        {"minimum", ">=", true, true},         {"maximum", "<=", true, false},
        {"exclusiveMinimum", ">", false, true}, {"exclusiveMaximum", "<", false, false},
    };
    const double number = value.as_number();
    for (const Bound& bound : kBounds) {
        const json::Value* limit_value = schema.find(bound.keyword);
        if (limit_value == nullptr || !limit_value->is_number()) {
            continue;
        }
        const double limit = limit_value->as_number();
        const bool inside = bound.lower ? (bound.inclusive ? number >= limit : number > limit)
                                        : (bound.inclusive ? number <= limit : number < limit);
        if (!inside) {
            return path + ": must be " + std::string(bound.relation) + " " +
                   json::format_double(limit) + ", found " + json::format_double(number);
        }
    }
    return std::nullopt;
}

/// "a number" / "an integer or null" for the `type` keyword.
std::string type_description(const json::Value& type) {
    const auto with_article = [](std::string_view name) {
        const bool an = !name.empty() && (name.front() == 'a' || name.front() == 'e' ||
                                          name.front() == 'i' || name.front() == 'o');
        return std::string(an ? "an " : "a ") + std::string(name);
    };
    if (type.is_string()) {
        return with_article(type.as_string());
    }
    std::string out;
    for (const json::Value& name : type.as_array()) {
        if (!out.empty()) {
            out += " or ";
        }
        out += with_article(name.as_string());
    }
    return out;
}

std::optional<std::string> check(const json::Value& instance, const json::Value& schema,
                                 const std::string& path, int depth) {
    if (depth > kMaxDepth) {
        return path + ": schema nesting is deeper than the engine supports";
    }
    if (schema.is_bool()) {
        if (schema.as_bool()) {
            return std::nullopt;
        }
        return path + ": no value is allowed here";
    }
    if (!schema.is_object()) {
        return path + ": schema is neither an object nor a boolean";
    }

    if (const json::Value* type = schema.find("type")) {
        bool matched = false;
        if (type->is_string()) {
            matched = matches_type(instance, type->as_string());
        } else if (type->is_array()) {
            for (const json::Value& name : type->as_array()) {
                matched = matched || matches_type(instance, name.as_string());
            }
        }
        if (!matched) {
            return path + ": expected " + type_description(*type) + ", found " + describe(instance);
        }
    }

    if (const json::Value* constant = schema.find("const")) {
        if (!json::equal(instance, *constant)) {
            return path + ": must equal " + json::canonical(*constant);
        }
    }
    if (const json::Value* options = schema.find("enum")) {
        bool listed = false;
        for (const json::Value& option : options->as_array()) {
            listed = listed || json::equal(instance, option);
        }
        if (!listed) {
            return path + ": must be one of " + json::canonical(*options);
        }
    }

    if (instance.is_number()) {
        if (auto violation = check_number(instance, schema, path)) {
            return violation;
        }
    }

    if (instance.is_string()) {
        if (const json::Value* length = schema.find("minLength")) {
            if (code_point_length(instance.as_string()) < static_cast<std::size_t>(length->as_integer())) {
                return path + ": must be at least " + std::to_string(length->as_integer()) +
                       " characters long";
            }
        }
    }

    if (instance.is_array()) {
        if (const json::Value* items = schema.find("items")) {
            const json::Value::Array& elements = instance.as_array();
            for (std::size_t index = 0; index < elements.size(); ++index) {
                if (auto violation = check(elements[index], *items,
                                           path + "/" + std::to_string(index), depth + 1)) {
                    return violation;
                }
            }
        }
    }

    if (instance.is_object()) {
        const json::Value::Object& members = instance.as_object();
        if (const json::Value* required = schema.find("required")) {
            for (const json::Value& name : required->as_array()) {
                if (instance.find(name.as_string()) == nullptr) {
                    return path + ": missing required member '" + name.as_string() + "'";
                }
            }
        }
        const json::Value* properties = schema.find("properties");
        const json::Value* additional = schema.find("additionalProperties");
        for (const auto& [name, member] : members) {
            const std::string member_path = path + "/" + name;
            const json::Value* property = properties == nullptr ? nullptr : properties->find(name);
            if (property != nullptr) {
                if (auto violation = check(member, *property, member_path, depth + 1)) {
                    return violation;
                }
                continue;
            }
            if (additional == nullptr || additional->is_bool()) {
                if (additional != nullptr && !additional->as_bool()) {
                    return member_path + ": additional members are not allowed";
                }
                continue;
            }
            if (auto violation = check(member, *additional, member_path, depth + 1)) {
                return violation;
            }
        }
    }

    if (const json::Value* all = schema.find("allOf")) {
        for (const json::Value& part : all->as_array()) {
            if (auto violation = check(instance, part, path, depth + 1)) {
                return violation;
            }
        }
    }
    if (const json::Value* any = schema.find("anyOf")) {
        bool matched = false;
        std::optional<std::string> first_violation;
        for (const json::Value& part : any->as_array()) {
            auto violation = check(instance, part, path, depth + 1);
            matched = matched || !violation;
            if (!first_violation) {
                first_violation = std::move(violation);
            }
        }
        if (!matched) {
            return first_violation;
        }
    }
    if (const json::Value* one = schema.find("oneOf")) {
        std::size_t matches = 0;
        for (const json::Value& part : one->as_array()) {
            if (!check(instance, part, path, depth + 1)) {
                ++matches;
            }
        }
        if (matches != 1) {
            return path + ": must match exactly one schema in oneOf, matched " +
                   std::to_string(matches);
        }
    }
    if (const json::Value* negated = schema.find("not")) {
        if (!check(instance, *negated, path, depth + 1)) {
            return path + ": must not match the schema in 'not'";
        }
    }
    return std::nullopt;
}

}  // namespace

std::optional<std::string> validate(const json::Value& instance, const json::Value& schema) {
    return check(instance, schema, "<root>", 0);
}

}  // namespace wsim::engine::json_schema
