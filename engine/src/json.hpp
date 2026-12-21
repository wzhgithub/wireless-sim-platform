// Minimal JSON value for the engine: strict parsing and deterministic serialization.
//
// The engine carries no third-party JSON dependency so that the C++20 core builds with nothing
// but a host compiler. Two serialization rules matter for the platform contracts:
//
// * `canonical()` reproduces `wsim.contracts.models.canonical_json_bytes` byte for byte
//   (sorted keys, `,`/`:` separators, CPython's shortest round-trip float spelling), so the
//   engine can recompute `build_plan_digest` and notice a tampered or truncated plan.
// * `pretty(indent)` reproduces `json.dumps(indent=..., ensure_ascii=False)`, so an exported
//   Engine Capability Manifest is diff-friendly and equal to a Python re-serialization.
#pragma once

#include <cstdint>
#include <initializer_list>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <variant>
#include <vector>

namespace wsim::engine::json {

/// A value was read with an accessor that does not match its type.
class TypeError : public std::logic_error {
  public:
    using std::logic_error::logic_error;
};

/// Text is not well-formed JSON (RFC 8259); `offset` is the first offending byte.
class ParseError : public std::runtime_error {
  public:
    ParseError(std::string message, std::size_t offset)
        : std::runtime_error(std::move(message)), offset_(offset) {}

    std::size_t offset() const noexcept { return offset_; }

  private:
    std::size_t offset_;
};

class Value {
  public:
    enum class Type : std::uint8_t { Null, Boolean, Integer, Number, String, Array, Object };
    using Array = std::vector<Value>;
    /// Keys are stored sorted, so serialization never depends on insertion order.
    using Object = std::map<std::string, Value, std::less<>>;

    Value(std::nullptr_t = nullptr) : storage_(std::monostate{}) {}
    Value(bool value) : storage_(value) {}
    Value(int value) : storage_(static_cast<std::int64_t>(value)) {}
    Value(std::int64_t value) : storage_(value) {}
    Value(double value) : storage_(value) {}
    Value(const char* value) : storage_(std::string(value)) {}
    Value(std::string value) : storage_(std::move(value)) {}
    Value(std::string_view value) : storage_(std::string(value)) {}
    Value(Array value) : storage_(std::move(value)) {}
    Value(Object value) : storage_(std::move(value)) {}

    static Value object() { return Value(Object{}); }
    static Value array() { return Value(Array{}); }
    /// An array built from literal elements: `Value::array_of({1, 2, "x"})`.
    static Value array_of(std::initializer_list<Value> elements) {
        return Value(Array(elements));
    }
    /// An object built from literal members: `Value::object_of({{"a", 1}, {"b", "x"}})`.
    static Value object_of(std::initializer_list<std::pair<std::string_view, Value>> members) {
        Object fields;
        for (const auto& [key, value] : members) {
            fields[std::string(key)] = value;
        }
        return Value(std::move(fields));
    }

    /// Parse one JSON document; trailing content, NaN/Infinity and invalid UTF-8 are rejected.
    static Value parse(std::string_view text);

    Type type() const noexcept { return static_cast<Type>(storage_.index()); }
    bool is_null() const noexcept { return type() == Type::Null; }
    bool is_bool() const noexcept { return type() == Type::Boolean; }
    bool is_integer() const noexcept { return type() == Type::Integer; }
    /// An integer also counts as a number, as it does in JSON.
    bool is_number() const noexcept {
        return type() == Type::Integer || type() == Type::Number;
    }
    bool is_string() const noexcept { return type() == Type::String; }
    bool is_array() const noexcept { return type() == Type::Array; }
    bool is_object() const noexcept { return type() == Type::Object; }

    bool as_bool() const;
    std::int64_t as_integer() const;
    /// The value as a double; an integer is widened.
    double as_number() const;
    const std::string& as_string() const;
    const Array& as_array() const;
    Array& as_array();
    const Object& as_object() const;
    Object& as_object();

    /// Size of an array or object; any other type is a `TypeError`.
    std::size_t size() const;

    // --- array access ---
    const Value& at(std::size_t index) const;
    Value& at(std::size_t index);
    void push_back(Value value) { as_array().push_back(std::move(value)); }

    // --- object access ---
    /// `nullptr` when the key is absent.
    const Value* find(std::string_view key) const;
    Value* find(std::string_view key);
    const Value& at(std::string_view key) const;
    /// Element access that inserts a null member, as `dict[key]` does on a mutable dict.
    Value& operator[](std::string_view key) { return as_object()[std::string(key)]; }
    /// Fluent member setter for building objects: `value.set("a", 1).set("b", "x")`.
    Value& set(std::string_view key, Value value);

  private:
    using Storage = std::variant<std::monostate, bool, std::int64_t, double, std::string, Array,
                                 Object>;

    Storage storage_;
};

/// Structural equality; an integer equals the number with the same value (`1 == 1.0`).
bool equal(const Value& left, const Value& right);
inline bool operator==(const Value& left, const Value& right) { return equal(left, right); }
inline bool operator!=(const Value& left, const Value& right) { return !equal(left, right); }

/// Spell a double the way CPython's `repr()` does (`1.0`, `0.1`, `1e-05`, `1.5e+300`).
std::string format_double(double value);

/// Compact canonical form: sorted keys, no whitespace, CPython float spelling.
std::string canonical(const Value& value);

/// Indented form equal to `json.dumps(value, indent=indent, ensure_ascii=False)` on sorted keys.
std::string pretty(const Value& value, int indent = 2);

}  // namespace wsim::engine::json
