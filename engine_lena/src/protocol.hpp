// protocol.hpp — JSON, the NDJSON frames and the nine commands of the engine control protocol.
//
// This is the engine's end of the control protocol whose other end is
// wsim/engine_lena/protocol.py. The platform writes one JSON object per line to the engine's
// standard input, {"req_id": N, "cmd": "...", ...}, and reads the engine's answer on standard
// output: {"req_id": N, "ok": true, ...}, or an error envelope
// {"req_id": N, "ok": false, "error_code": "...", "message": "...", "details": {...}}.
// Between a request and its answer the engine may write event frames, which have an "event"
// member and no "req_id": {"event": "progress", "sim_time_s": 0.5, "packets": 12000}.
//
// The nine commands, in the order a run uses them: hello, capability, prepare, step_until,
// snapshot, apply_knob, checkpoint, collect, shutdown.
//
// This file depends on the C++ standard library only, so it can be exercised without ns-3.

#pragma once

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <type_traits>
#include <utility>
#include <vector>

namespace wsim_lena {

// ---------------------------------------------------------------------------
// JSON
// ---------------------------------------------------------------------------

/// A JSON value that could not be read or cannot be written.
class JsonError : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

/// A JSON value. Objects keep their keys sorted, so the same value is always the same bytes.
///
/// A number is kept as it was written: one without a fraction or an exponent is an integer,
/// held exactly in 64 bits and written back with the same digits, and any other is a double.
/// A seed of 64 bits would not survive being made a double first: 2^53 + 1 has no double.
class Json {
 public:
  enum class Type { Null, Boolean, Integer, Number, String, Array, Object };
  using Array = std::vector<Json>;
  using Object = std::map<std::string, Json>;

  Json() = default;
  Json(std::nullptr_t) {}  // NOLINT(google-explicit-constructor)
  Json(bool value) : type_(Type::Boolean), boolean_(value) {}
  /// An integer of any width, kept exactly in the 64 bits it needs.
  template <typename Integer, typename = std::enable_if_t<std::is_integral_v<Integer>>>
  Json(Integer value) : type_(Type::Integer) {
    if constexpr (std::is_signed_v<Integer>) {
      negative_ = value < 0;
      integer_ = value < 0 ? 0U - static_cast<std::uint64_t>(value)
                           : static_cast<std::uint64_t>(value);
    } else {
      integer_ = static_cast<std::uint64_t>(value);
    }
  }
  Json(double value) : type_(Type::Number), number_(value) {}
  Json(const char* value) : type_(Type::String), text_(value) {}
  Json(std::string value) : type_(Type::String), text_(std::move(value)) {}
  Json(Array value) : type_(Type::Array), items_(std::make_shared<Array>(std::move(value))) {}
  Json(Object value)
      : type_(Type::Object), members_(std::make_shared<Object>(std::move(value))) {}

  static Json object() { return Object{}; }
  static Json array() { return Array{}; }

  Type type() const { return type_; }
  bool is(Type expected) const { return type_ == expected; }
  bool is_null() const { return type_ == Type::Null; }
  bool is_boolean() const { return type_ == Type::Boolean; }
  bool is_integer() const { return type_ == Type::Integer; }
  bool is_negative_integer() const { return type_ == Type::Integer && negative_; }
  bool is_number() const { return type_ == Type::Number || type_ == Type::Integer; }
  bool is_string() const { return type_ == Type::String; }
  bool is_array() const { return type_ == Type::Array; }
  bool is_object() const { return type_ == Type::Object; }

  bool as_boolean() const {
    expect(Type::Boolean, "a boolean");
    return boolean_;
  }

  /// The number as a double. An integer that needs more than a double's 53 bits loses precision.
  double as_number() const {
    if (type_ == Type::Integer) {
      const double magnitude = static_cast<double>(integer_);
      return negative_ ? -magnitude : magnitude;
    }
    expect(Type::Number, "a number");
    return number_;
  }

  /// The number as an integer, when it is whole and fits the 64 signed bits.
  std::int64_t as_integer() const {
    if (type_ == Type::Integer) {
      if (negative_) {
        return static_cast<std::int64_t>(0U - integer_);  // two's complement of the magnitude
      }
      if (integer_ > static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max())) {
        throw JsonError("expected an integer that fits 64 signed bits, found " + dump());
      }
      return static_cast<std::int64_t>(integer_);
    }
    const double value = as_number();
    if (std::floor(value) != value || value < -9.2e18 || value > 9.2e18) {
      throw JsonError("expected a whole number, found " + format_number(value));
    }
    return static_cast<std::int64_t>(value);
  }

  /// The number as an integer of the 64 unsigned bits, which is what a seed is.
  std::uint64_t as_unsigned() const {
    if (type_ != Type::Integer || negative_) {
      throw JsonError("expected an integer that is not negative, found " + dump());
    }
    return integer_;
  }

  const std::string& as_string() const {
    expect(Type::String, "a string");
    return text_;
  }

  const Array& items() const {
    expect(Type::Array, "an array");
    return *items_;
  }

  /// The array that is the member ``key`` of an object.
  const Array& items(const std::string& key) const { return at(key).items(); }

  const Object& members() const {
    expect(Type::Object, "an object");
    return *members_;
  }

  /// The member ``key`` of an object, or nullptr when there is none.
  const Json* find(const std::string& key) const {
    if (!is_object()) {
      return nullptr;
    }
    const auto found = members_->find(key);
    return found == members_->end() ? nullptr : &found->second;
  }

  bool has(const std::string& key) const { return find(key) != nullptr; }

  /// Put ``value`` under ``key`` of an object, replacing what was there.
  Json& set(std::string key, Json value) {
    expect(Type::Object, "an object");
    if (members_.use_count() != 1) {
      members_ = std::make_shared<Object>(*members_);  // copy on first write
    }
    (*members_)[std::move(key)] = std::move(value);
    return *this;
  }

  /// Append ``value`` to an array.
  Json& push(Json value) {
    expect(Type::Array, "an array");
    if (items_.use_count() != 1) {
      items_ = std::make_shared<Array>(*items_);
    }
    items_->push_back(std::move(value));
    return *this;
  }

  // Typed reads of an object's members. Each throws JsonError when the member is missing.

  const std::string& string(const std::string& key) const { return at(key).as_string(); }

  double number(const std::string& key) const { return at(key).as_number(); }

  std::int64_t integer(const std::string& key) const { return at(key).as_integer(); }

  bool boolean(const std::string& key) const { return at(key).as_boolean(); }

  double number_or(const std::string& key, double fallback) const {
    const Json* found = find(key);
    return found == nullptr || found->is_null() ? fallback : found->as_number();
  }

  std::string string_or(const std::string& key, std::string fallback) const {
    const Json* found = find(key);
    return found == nullptr || found->is_null() ? fallback : found->as_string();
  }

  /// The value as one line of JSON. Refuses a number that is NaN or infinite.
  std::string dump() const {
    std::string out;
    write(out);
    return out;
  }

  /// Read one JSON value from all of ``text``.
  static Json parse(std::string_view text);

 private:
  void expect(Type expected, const char* what) const {
    if (type_ != expected) {
      throw JsonError(std::string("expected ") + what + ", found " + describe(type_));
    }
  }

  const Json& at(const std::string& key) const {
    const Json* found = find(key);
    if (found == nullptr) {
      throw JsonError("no member '" + key + "'");
    }
    return *found;
  }

  static const char* describe(Type type) {
    switch (type) {
      case Type::Null:
        return "null";
      case Type::Boolean:
        return "a boolean";
      case Type::Integer:
        return "an integer";
      case Type::Number:
        return "a number";
      case Type::String:
        return "a string";
      case Type::Array:
        return "an array";
      case Type::Object:
        return "an object";
    }
    return "a value";
  }

  /// The shortest decimal that reads back as the same double.
  static std::string format_number(double value) {
    if (std::isnan(value) || std::isinf(value)) {
      throw JsonError("a number that is NaN or infinite cannot be written as JSON");
    }
    for (int digits = 15; digits <= 17; ++digits) {
      char text[40];
      std::snprintf(text, sizeof text, "%.*g", digits, value);
      if (std::strtod(text, nullptr) == value) {
        return text;
      }
    }
    return "0";  // unreachable: 17 significant digits always read back
  }

  static void write_string(std::string& out, const std::string& text) {
    static const char* hex = "0123456789abcdef";
    out += '"';
    for (char byte : text) {
      const auto value = static_cast<unsigned char>(byte);
      switch (value) {
        case '"':
          out += "\\\"";
          break;
        case '\\':
          out += "\\\\";
          break;
        case '\n':
          out += "\\n";
          break;
        case '\r':
          out += "\\r";
          break;
        case '\t':
          out += "\\t";
          break;
        case '\b':
          out += "\\b";
          break;
        case '\f':
          out += "\\f";
          break;
        default:
          if (value < 0x20) {
            out += "\\u00";
            out += hex[value >> 4];
            out += hex[value & 0x0f];
          } else {
            out += byte;
          }
      }
    }
    out += '"';
  }

  void write(std::string& out) const {
    switch (type_) {
      case Type::Null:
        out += "null";
        break;
      case Type::Boolean:
        out += boolean_ ? "true" : "false";
        break;
      case Type::Integer:
        out += negative_ ? "-" + std::to_string(integer_) : std::to_string(integer_);
        break;
      case Type::Number:
        out += format_number(number_);
        break;
      case Type::String:
        write_string(out, text_);
        break;
      case Type::Array:
        out += '[';
        for (std::size_t index = 0; index < items_->size(); ++index) {
          if (index > 0) {
            out += ',';
          }
          (*items_)[index].write(out);
        }
        out += ']';
        break;
      case Type::Object:
        out += '{';
        {
          bool first = true;
          for (const auto& [key, value] : *members_) {
            if (!first) {
              out += ',';
            }
            first = false;
            write_string(out, key);
            out += ':';
            value.write(out);
          }
        }
        out += '}';
        break;
    }
  }

  Type type_ = Type::Null;
  bool boolean_ = false;
  // An integer: its magnitude, and whether it was written with a minus sign.
  std::uint64_t integer_ = 0;
  bool negative_ = false;
  double number_ = 0.0;
  std::string text_;
  // A payload is shared by copies of a value and made private to this one before it is changed.
  std::shared_ptr<Array> items_;
  std::shared_ptr<Object> members_;
};

/// A recursive-descent reader of JSON text.
class JsonParser {
 public:
  explicit JsonParser(std::string_view text) : text_(text) {}

  Json read() {
    skip_space();
    Json value = read_value(0);
    skip_space();
    if (position_ != text_.size()) {
      fail("text follows the JSON value");
    }
    return value;
  }

 private:
  static constexpr int kMaxDepth = 200;

  [[noreturn]] void fail(const std::string& what) const {
    throw JsonError("invalid JSON at character " + std::to_string(position_) + ": " + what);
  }

  bool at_end() const { return position_ >= text_.size(); }

  char peek() const {
    if (at_end()) {
      fail("the text ends early");
    }
    return text_[position_];
  }

  void skip_space() {
    while (!at_end()) {
      const char current = text_[position_];
      if (current != ' ' && current != '\t' && current != '\n' && current != '\r') {
        break;
      }
      ++position_;
    }
  }

  void expect_literal(std::string_view literal) {
    if (text_.substr(position_, literal.size()) != literal) {
      fail(std::string("expected '") + std::string(literal) + "'");
    }
    position_ += literal.size();
  }

  Json read_value(int depth) {
    if (depth > kMaxDepth) {
      fail("the value is nested more deeply than " + std::to_string(kMaxDepth) + " levels");
    }
    switch (peek()) {
      case 'n':
        expect_literal("null");
        return Json(nullptr);
      case 't':
        expect_literal("true");
        return Json(true);
      case 'f':
        expect_literal("false");
        return Json(false);
      case '"':
        return Json(read_string());
      case '[':
        return read_array(depth);
      case '{':
        return read_object(depth);
      default:
        return read_number();
    }
  }

  Json read_array(int depth) {
    ++position_;  // '['
    Json::Array items;
    skip_space();
    if (peek() == ']') {
      ++position_;
      return Json(std::move(items));
    }
    while (true) {
      skip_space();
      items.push_back(read_value(depth + 1));
      skip_space();
      const char next = peek();
      ++position_;
      if (next == ']') {
        return Json(std::move(items));
      }
      if (next != ',') {
        fail("expected ',' or ']' between the items of an array");
      }
    }
  }

  Json read_object(int depth) {
    ++position_;  // '{'
    Json::Object members;
    skip_space();
    if (peek() == '}') {
      ++position_;
      return Json(std::move(members));
    }
    while (true) {
      skip_space();
      std::string key = read_string();
      if (members.find(key) != members.end()) {
        fail("the key '" + key + "' appears more than once in an object");
      }
      skip_space();
      if (peek() != ':') {
        fail("expected ':' after a key");
      }
      ++position_;
      skip_space();
      members.emplace(std::move(key), read_value(depth + 1));
      skip_space();
      const char next = peek();
      ++position_;
      if (next == '}') {
        return Json(std::move(members));
      }
      if (next != ',') {
        fail("expected ',' or '}' between the members of an object");
      }
    }
  }

  static void append_utf8(std::string& out, unsigned int code_point) {
    if (code_point < 0x80) {
      out += static_cast<char>(code_point);
    } else if (code_point < 0x800) {
      out += static_cast<char>(0xc0 | (code_point >> 6));
      out += static_cast<char>(0x80 | (code_point & 0x3f));
    } else if (code_point < 0x10000) {
      out += static_cast<char>(0xe0 | (code_point >> 12));
      out += static_cast<char>(0x80 | ((code_point >> 6) & 0x3f));
      out += static_cast<char>(0x80 | (code_point & 0x3f));
    } else {
      out += static_cast<char>(0xf0 | (code_point >> 18));
      out += static_cast<char>(0x80 | ((code_point >> 12) & 0x3f));
      out += static_cast<char>(0x80 | ((code_point >> 6) & 0x3f));
      out += static_cast<char>(0x80 | (code_point & 0x3f));
    }
  }

  unsigned int read_hex4() {
    if (position_ + 4 > text_.size()) {
      fail("a \\u escape needs four hexadecimal digits");
    }
    unsigned int value = 0;
    for (int index = 0; index < 4; ++index) {
      const char digit = text_[position_ + static_cast<std::size_t>(index)];
      unsigned int nibble;
      if (digit >= '0' && digit <= '9') {
        nibble = static_cast<unsigned int>(digit - '0');
      } else if (digit >= 'a' && digit <= 'f') {
        nibble = static_cast<unsigned int>(digit - 'a' + 10);
      } else if (digit >= 'A' && digit <= 'F') {
        nibble = static_cast<unsigned int>(digit - 'A' + 10);
      } else {
        fail("a \\u escape needs four hexadecimal digits");
      }
      value = (value << 4) | nibble;
    }
    position_ += 4;
    return value;
  }

  std::string read_string() {
    if (peek() != '"') {
      fail("expected a string");
    }
    ++position_;
    std::string out;
    while (true) {
      if (at_end()) {
        fail("a string does not end");
      }
      const unsigned char current = static_cast<unsigned char>(text_[position_++]);
      if (current == '"') {
        return out;
      }
      if (current < 0x20) {
        fail("a control character in a string");
      }
      if (current != '\\') {
        out += static_cast<char>(current);
        continue;
      }
      if (at_end()) {
        fail("a string does not end");
      }
      const char escape = text_[position_++];
      switch (escape) {
        case '"':
          out += '"';
          break;
        case '\\':
          out += '\\';
          break;
        case '/':
          out += '/';
          break;
        case 'b':
          out += '\b';
          break;
        case 'f':
          out += '\f';
          break;
        case 'n':
          out += '\n';
          break;
        case 'r':
          out += '\r';
          break;
        case 't':
          out += '\t';
          break;
        case 'u': {
          unsigned int code_point = read_hex4();
          if (code_point >= 0xd800 && code_point <= 0xdbff) {
            // A high surrogate is only meaningful followed by a low one.
            if (position_ + 1 < text_.size() && text_[position_] == '\\' &&
                text_[position_ + 1] == 'u') {
              position_ += 2;
              const unsigned int low = read_hex4();
              if (low < 0xdc00 || low > 0xdfff) {
                fail("a high surrogate is not followed by a low one");
              }
              code_point = 0x10000 + ((code_point - 0xd800) << 10) + (low - 0xdc00);
            } else {
              fail("a high surrogate is not followed by a low one");
            }
          } else if (code_point >= 0xdc00 && code_point <= 0xdfff) {
            fail("a low surrogate does not follow a high one");
          }
          append_utf8(out, code_point);
          break;
        }
        default:
          fail("an unknown escape in a string");
      }
    }
  }

  Json read_number() {
    const std::size_t start = position_;
    if (peek() == '-') {
      ++position_;
    }
    std::size_t digits = 0;
    while (!at_end() && text_[position_] >= '0' && text_[position_] <= '9') {
      ++position_;
      ++digits;
    }
    if (digits == 0) {
      fail("expected a value");
    }
    const std::size_t first_digit = start + (text_[start] == '-' ? 1 : 0);
    if (digits > 1 && text_[first_digit] == '0') {
      fail("a number may not start with a zero followed by a digit");
    }
    if (!at_end() && text_[position_] == '.') {
      ++position_;
      std::size_t fraction = 0;
      while (!at_end() && text_[position_] >= '0' && text_[position_] <= '9') {
        ++position_;
        ++fraction;
      }
      if (fraction == 0) {
        fail("a decimal point needs a digit after it");
      }
    }
    if (!at_end() && (text_[position_] == 'e' || text_[position_] == 'E')) {
      ++position_;
      if (!at_end() && (text_[position_] == '+' || text_[position_] == '-')) {
        ++position_;
      }
      std::size_t exponent = 0;
      while (!at_end() && text_[position_] >= '0' && text_[position_] <= '9') {
        ++position_;
        ++exponent;
      }
      if (exponent == 0) {
        fail("an exponent needs a digit");
      }
    }
    // A token that is nothing but digits is an integer. It is read digit by digit into 64
    // bits, so that nothing is rounded on the way; anything with a fraction or an exponent is
    // a double.
    if (position_ == first_digit + digits) {
      std::uint64_t magnitude = 0;
      bool exact = true;
      for (std::size_t index = first_digit; index < position_; ++index) {
        const auto digit = static_cast<std::uint64_t>(text_[index] - '0');
        if (magnitude > (std::numeric_limits<std::uint64_t>::max() - digit) / 10) {
          exact = false;  // more digits than 64 bits hold: it is kept as a double
          break;
        }
        magnitude = magnitude * 10 + digit;
      }
      const bool negative = text_[start] == '-';
      if (exact && (!negative || magnitude <= (std::uint64_t{1} << 63))) {
        return negative ? Json(static_cast<std::int64_t>(0U - magnitude)) : Json(magnitude);
      }
    }

    const std::string token(text_.substr(start, position_ - start));
    char* end = nullptr;
    const double value = std::strtod(token.c_str(), &end);
    if (end != token.c_str() + token.size() || std::isnan(value) || std::isinf(value)) {
      fail("'" + token + "' is not a finite number");
    }
    return Json(value);
  }

  std::string_view text_;
  std::size_t position_ = 0;
};

inline Json Json::parse(std::string_view text) {
  return JsonParser(text).read();
}

// ---------------------------------------------------------------------------
// Errors and frames of the control protocol
// ---------------------------------------------------------------------------

/// The codes of the error envelope. The platform maps each to one of its own errors.
namespace error_code {
inline constexpr char kSchemaValidation[] = "SCHEMA_VALIDATION_ERROR";
inline constexpr char kSemanticValidation[] = "SEMANTIC_VALIDATION_ERROR";
inline constexpr char kCapabilityMismatch[] = "ENGINE_CAPABILITY_MISMATCH";
inline constexpr char kPrepareFailed[] = "ENGINE_PREPARE_FAILED";
inline constexpr char kArtifactIntegrity[] = "ARTIFACT_INTEGRITY_ERROR";
inline constexpr char kExecution[] = "ENGINE_EXECUTION_ERROR";
inline constexpr char kTimeout[] = "ENGINE_TIMEOUT";
}  // namespace error_code

/// A command the engine refuses. It becomes the error envelope of the answer.
class EngineError : public std::runtime_error {
 public:
  EngineError(std::string code, std::string message, Json details = Json::object())
      : std::runtime_error(std::move(message)), code_(std::move(code)), details_(std::move(details)) {}

  const std::string& code() const { return code_; }
  const Json& details() const { return details_; }

 private:
  std::string code_;
  Json details_;
};

constexpr char kProtocolVersion[] = "2.0";
constexpr char kEngineId[] = "ns3-5g-lena";
constexpr char kCapabilityApi[] = "1.1.0";

/// Check the greeting the platform sent against the seed the engine was started with.
///
/// The platform sends the seed it started the engine with, so a greeting that does not carry it,
/// or that names another version of the protocol, is this engine's fault and not the request's:
/// it is refused as ENGINE_EXECUTION_ERROR. The seed is compared as the exact integer it is, over
/// the whole range of 64 bits.
inline void check_greeting(const Json& request, std::uint64_t seed) {
  const Json* version = request.find("protocol_version");
  if (version == nullptr || !version->is_string() || version->as_string() != kProtocolVersion) {
    throw EngineError(
        error_code::kExecution,
        "this engine speaks another version of the control protocol than the greeting names",
        Json::object()
            .set("expected_protocol_version", kProtocolVersion)
            .set("found_protocol_version", version == nullptr ? Json() : *version));
  }
  const Json* given = request.find("seed");
  if (given == nullptr || !given->is_integer() || given->is_negative_integer() ||
      given->as_unsigned() != seed) {
    throw EngineError(
        error_code::kExecution,
        "this engine was started with another seed than it was greeted with",
        Json::object()
            .set("expected_seed", seed)
            .set("found_seed", given == nullptr ? Json() : *given));
  }
}
constexpr char kProgressEvent[] = "progress";

/// The answer to request ``reqId``: the members of ``payload`` beside ``req_id`` and ``ok``.
inline Json make_answer(std::int64_t reqId, Json payload = Json::object()) {
  Json answer = std::move(payload);
  answer.set("req_id", reqId);
  answer.set("ok", true);
  return answer;
}

/// The error envelope: the refusal of request ``reqId``.
inline Json make_refusal(
    std::int64_t reqId, const std::string& code, const std::string& message, Json details = Json::object()) {
  Json refusal = Json::object();
  refusal.set("req_id", reqId);
  refusal.set("ok", false);
  refusal.set("error_code", code);
  refusal.set("message", message);
  refusal.set("details", std::move(details));
  return refusal;
}

/// Write ``frame`` as one line and flush, so the platform reads it at once.
/// Throws std::runtime_error when the stream cannot be written.
inline void write_frame(std::FILE* out, const Json& frame) {
  const std::string line = frame.dump() + "\n";
  if (std::fwrite(line.data(), 1, line.size(), out) != line.size() || std::fflush(out) != 0) {
    throw std::runtime_error("cannot write to the control stream");
  }
}

/// Read the next line of the control stream, without its line break. False at the end of input.
inline bool read_line(std::FILE* in, std::string& line) {
  line.clear();
  int current = 0;
  while ((current = std::fgetc(in)) != EOF) {
    if (current == '\n') {
      return true;
    }
    line += static_cast<char>(current);
  }
  return !line.empty();
}

}  // namespace wsim_lena
