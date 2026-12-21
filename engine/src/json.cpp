#include "json.hpp"

#include <cerrno>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <cstdio>

namespace wsim::engine::json {

namespace {

constexpr int kMaxDepth = 200;

const char* type_name(Value::Type type) {
    switch (type) {
        case Value::Type::Null:
            return "null";
        case Value::Type::Boolean:
            return "boolean";
        case Value::Type::Integer:
            return "integer";
        case Value::Type::Number:
            return "number";
        case Value::Type::String:
            return "string";
        case Value::Type::Array:
            return "array";
        case Value::Type::Object:
            return "object";
    }
    return "?";
}

[[noreturn]] void wrong_type(Value::Type expected, Value::Type found) {
    throw TypeError(std::string("expected a JSON ") + type_name(expected) + ", found " +
                    type_name(found));
}

/// Whether `text` is well-formed UTF-8 (rejects overlong forms, surrogates and > U+10FFFF).
bool is_valid_utf8(std::string_view text) {
    for (std::size_t index = 0; index < text.size();) {
        const auto first = static_cast<unsigned char>(text[index]);
        int extra = 0;
        std::uint32_t code_point = 0;
        std::uint32_t lowest = 0;
        if (first < 0x80) {
            code_point = first;
        } else if ((first & 0xE0) == 0xC0) {
            extra = 1;
            code_point = first & 0x1F;
            lowest = 0x80;
        } else if ((first & 0xF0) == 0xE0) {
            extra = 2;
            code_point = first & 0x0F;
            lowest = 0x800;
        } else if ((first & 0xF8) == 0xF0) {
            extra = 3;
            code_point = first & 0x07;
            lowest = 0x10000;
        } else {
            return false;
        }
        if (index + static_cast<std::size_t>(extra) >= text.size()) {
            return false;
        }
        for (int follow = 1; follow <= extra; ++follow) {
            const auto byte = static_cast<unsigned char>(text[index + static_cast<std::size_t>(follow)]);
            if ((byte & 0xC0) != 0x80) {
                return false;
            }
            code_point = (code_point << 6) | (byte & 0x3F);
        }
        if (code_point < lowest || code_point > 0x10FFFF ||
            (code_point >= 0xD800 && code_point <= 0xDFFF)) {
            return false;
        }
        index += static_cast<std::size_t>(extra) + 1;
    }
    return true;
}

void append_utf8(std::string& out, std::uint32_t code_point) {
    if (code_point < 0x80) {
        out.push_back(static_cast<char>(code_point));
    } else if (code_point < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (code_point >> 6)));
        out.push_back(static_cast<char>(0x80 | (code_point & 0x3F)));
    } else if (code_point < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (code_point >> 12)));
        out.push_back(static_cast<char>(0x80 | ((code_point >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (code_point & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (code_point >> 18)));
        out.push_back(static_cast<char>(0x80 | ((code_point >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((code_point >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (code_point & 0x3F)));
    }
}

class Parser {
  public:
    explicit Parser(std::string_view text) : text_(text) {}

    Value parse_document() {
        skip_whitespace();
        Value value = parse_value(0);
        skip_whitespace();
        if (position_ != text_.size()) {
            fail("unexpected content after the JSON document");
        }
        return value;
    }

  private:
    std::string_view text_;
    std::size_t position_ = 0;

    [[noreturn]] void fail(std::string_view message) const {
        throw ParseError(std::string(message), position_);
    }

    bool consume(char expected) {
        if (position_ < text_.size() && text_[position_] == expected) {
            ++position_;
            return true;
        }
        return false;
    }

    void skip_whitespace() {
        while (position_ < text_.size()) {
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

    Value parse_value(int depth) {
        if (depth > kMaxDepth) {
            fail("JSON nesting is deeper than the engine supports");
        }
        if (position_ >= text_.size()) {
            fail("unexpected end of input");
        }
        switch (text_[position_]) {
            case 'n':
                expect_literal("null");
                return Value(nullptr);
            case 't':
                expect_literal("true");
                return Value(true);
            case 'f':
                expect_literal("false");
                return Value(false);
            case '"':
                return Value(parse_string());
            case '[':
                return parse_array(depth);
            case '{':
                return parse_object(depth);
            default:
                return parse_number();
        }
    }

    Value parse_array(int depth) {
        ++position_;  // '['
        Value::Array items;
        skip_whitespace();
        if (consume(']')) {
            return Value(std::move(items));
        }
        while (true) {
            skip_whitespace();
            items.push_back(parse_value(depth + 1));
            skip_whitespace();
            if (consume(',')) {
                continue;
            }
            if (consume(']')) {
                return Value(std::move(items));
            }
            fail("expected ',' or ']' in an array");
        }
    }

    Value parse_object(int depth) {
        ++position_;  // '{'
        Value::Object fields;
        skip_whitespace();
        if (consume('}')) {
            return Value(std::move(fields));
        }
        while (true) {
            skip_whitespace();
            if (position_ >= text_.size() || text_[position_] != '"') {
                fail("expected a string object key");
            }
            std::string key = parse_string();
            skip_whitespace();
            if (!consume(':')) {
                fail("expected ':' after an object key");
            }
            skip_whitespace();
            // A repeated key keeps its last value, as Python's json.loads does.
            fields[std::move(key)] = parse_value(depth + 1);
            skip_whitespace();
            if (consume(',')) {
                continue;
            }
            if (consume('}')) {
                return Value(std::move(fields));
            }
            fail("expected ',' or '}' in an object");
        }
    }

    std::string parse_string() {
        ++position_;  // opening quote
        std::string out;
        while (true) {
            if (position_ >= text_.size()) {
                fail("unterminated string");
            }
            const unsigned char current = static_cast<unsigned char>(text_[position_]);
            if (current == '"') {
                ++position_;
                return out;
            }
            if (current < 0x20) {
                fail("raw control character inside a string");
            }
            if (current != '\\') {
                out.push_back(static_cast<char>(current));
                ++position_;
                continue;
            }
            ++position_;
            if (position_ >= text_.size()) {
                fail("unterminated escape sequence");
            }
            const char escape = text_[position_++];
            switch (escape) {
                case '"':
                    out.push_back('"');
                    break;
                case '\\':
                    out.push_back('\\');
                    break;
                case '/':
                    out.push_back('/');
                    break;
                case 'b':
                    out.push_back('\b');
                    break;
                case 'f':
                    out.push_back('\f');
                    break;
                case 'n':
                    out.push_back('\n');
                    break;
                case 'r':
                    out.push_back('\r');
                    break;
                case 't':
                    out.push_back('\t');
                    break;
                case 'u': {
                    std::uint32_t code_point = parse_hex4();
                    if (code_point >= 0xD800 && code_point <= 0xDBFF) {
                        // A high surrogate must be followed by an escaped low surrogate.
                        if (text_.substr(position_, 2) != "\\u") {
                            fail("unpaired UTF-16 surrogate in a string");
                        }
                        position_ += 2;
                        const std::uint32_t low = parse_hex4();
                        if (low < 0xDC00 || low > 0xDFFF) {
                            fail("unpaired UTF-16 surrogate in a string");
                        }
                        code_point = 0x10000 + ((code_point - 0xD800) << 10) + (low - 0xDC00);
                    } else if (code_point >= 0xDC00 && code_point <= 0xDFFF) {
                        fail("unpaired UTF-16 surrogate in a string");
                    }
                    append_utf8(out, code_point);
                    break;
                }
                default:
                    fail("unknown escape sequence in a string");
            }
        }
    }

    std::uint32_t parse_hex4() {
        std::uint32_t value = 0;
        for (int digit = 0; digit < 4; ++digit) {
            if (position_ >= text_.size()) {
                fail("truncated \\u escape in a string");
            }
            const char hex = text_[position_++];
            value <<= 4;
            if (hex >= '0' && hex <= '9') {
                value |= static_cast<std::uint32_t>(hex - '0');
            } else if (hex >= 'a' && hex <= 'f') {
                value |= static_cast<std::uint32_t>(hex - 'a' + 10);
            } else if (hex >= 'A' && hex <= 'F') {
                value |= static_cast<std::uint32_t>(hex - 'A' + 10);
            } else {
                fail("invalid hexadecimal digit in a \\u escape");
            }
        }
        return value;
    }

    Value parse_number() {
        const std::size_t start = position_;
        consume('-');
        if (consume('0')) {
            // "01" is not JSON: a leading zero may only be followed by '.', 'e' or 'E'.
        } else if (position_ < text_.size() && text_[position_] >= '1' && text_[position_] <= '9') {
            while (position_ < text_.size() && text_[position_] >= '0' &&
                   text_[position_] <= '9') {
                ++position_;
            }
        } else {
            fail("expected a JSON value");
        }
        bool is_integer = true;
        if (consume('.')) {
            is_integer = false;
            const std::size_t digits = position_;
            while (position_ < text_.size() && text_[position_] >= '0' &&
                   text_[position_] <= '9') {
                ++position_;
            }
            if (position_ == digits) {
                fail("expected digits after the decimal point");
            }
        }
        if (position_ < text_.size() &&
            (text_[position_] == 'e' || text_[position_] == 'E')) {
            is_integer = false;
            ++position_;
            if (!consume('+')) {
                consume('-');
            }
            const std::size_t digits = position_;
            while (position_ < text_.size() && text_[position_] >= '0' &&
                   text_[position_] <= '9') {
                ++position_;
            }
            if (position_ == digits) {
                fail("expected digits in the exponent");
            }
        }
        const std::string_view lexeme = text_.substr(start, position_ - start);
        if (is_integer) {
            std::int64_t integer = 0;
            const auto [end, error] =
                std::from_chars(lexeme.data(), lexeme.data() + lexeme.size(), integer);
            if (error == std::errc::result_out_of_range) {
                fail("integer is outside the 64-bit range the engine supports");
            }
            if (error != std::errc{} || end != lexeme.data() + lexeme.size()) {
                fail("malformed integer");
            }
            return Value(integer);
        }
        // strtod parses a correctly rounded double on every supported platform (Apple's libc++
        // does not offer the floating-point std::from_chars before macOS 26). The program never
        // leaves the "C" locale, and an unconsumed suffix is rejected, so a different decimal
        // point can only fail the parse, never change the value.
        const std::string text(lexeme);
        errno = 0;
        char* end_of_number = nullptr;
        const double number = std::strtod(text.c_str(), &end_of_number);
        if (end_of_number != text.c_str() + text.size()) {
            fail("malformed number");
        }
        if (!std::isfinite(number)) {
            fail("number is outside the finite double range");
        }
        return Value(number);
    }
};

class Writer {
  public:
    explicit Writer(std::string& out, int indent) : out_(out), indent_(indent) {}

    void write(const Value& value, int level) {
        switch (value.type()) {
            case Value::Type::Null:
                out_ += "null";
                break;
            case Value::Type::Boolean:
                out_ += value.as_bool() ? "true" : "false";
                break;
            case Value::Type::Integer:
                write_integer(value.as_integer());
                break;
            case Value::Type::Number:
                out_ += format_double(value.as_number());
                break;
            case Value::Type::String:
                write_string(value.as_string());
                break;
            case Value::Type::Array:
                write_array(value.as_array(), level);
                break;
            case Value::Type::Object:
                write_object(value.as_object(), level);
                break;
        }
    }

  private:
    std::string& out_;
    int indent_;

    void newline(int level) {
        if (indent_ > 0) {
            out_.push_back('\n');
            out_.append(static_cast<std::size_t>(indent_) * static_cast<std::size_t>(level), ' ');
        }
    }

    void write_integer(std::int64_t value) {
        char buffer[24];
        const int written = std::snprintf(buffer, sizeof(buffer), "%lld",
                                          static_cast<long long>(value));
        out_.append(buffer, static_cast<std::size_t>(written));
    }

    void write_string(const std::string& value) {
        out_.push_back('"');
        for (const char raw : value) {
            const auto code = static_cast<unsigned char>(raw);
            switch (code) {
                case '"':
                    out_ += "\\\"";
                    break;
                case '\\':
                    out_ += "\\\\";
                    break;
                case '\b':
                    out_ += "\\b";
                    break;
                case '\f':
                    out_ += "\\f";
                    break;
                case '\n':
                    out_ += "\\n";
                    break;
                case '\r':
                    out_ += "\\r";
                    break;
                case '\t':
                    out_ += "\\t";
                    break;
                default:
                    if (code < 0x20) {
                        char buffer[8];
                        std::snprintf(buffer, sizeof(buffer), "\\u%04x", code);
                        out_ += buffer;
                    } else {
                        out_.push_back(raw);
                    }
            }
        }
        out_.push_back('"');
    }

    void write_array(const Value::Array& items, int level) {
        if (items.empty()) {
            out_ += "[]";
            return;
        }
        out_.push_back('[');
        for (std::size_t index = 0; index < items.size(); ++index) {
            if (index > 0) {
                out_.push_back(',');
            }
            newline(level + 1);
            write(items[index], level + 1);
        }
        newline(level);
        out_.push_back(']');
    }

    void write_object(const Value::Object& fields, int level) {
        if (fields.empty()) {
            out_ += "{}";
            return;
        }
        out_.push_back('{');
        bool first = true;
        for (const auto& [key, value] : fields) {
            if (!first) {
                out_.push_back(',');
            }
            first = false;
            newline(level + 1);
            write_string(key);
            out_ += indent_ > 0 ? ": " : ":";
            write(value, level + 1);
        }
        newline(level);
        out_.push_back('}');
    }
};

}  // namespace

// ---------------------------------------------------------------------------
// Value
// ---------------------------------------------------------------------------

bool Value::as_bool() const {
    if (!is_bool()) {
        wrong_type(Type::Boolean, type());
    }
    return std::get<bool>(storage_);
}

std::int64_t Value::as_integer() const {
    if (!is_integer()) {
        wrong_type(Type::Integer, type());
    }
    return std::get<std::int64_t>(storage_);
}

double Value::as_number() const {
    if (type() == Type::Integer) {
        return static_cast<double>(std::get<std::int64_t>(storage_));
    }
    if (!is_number()) {
        wrong_type(Type::Number, type());
    }
    return std::get<double>(storage_);
}

const std::string& Value::as_string() const {
    if (!is_string()) {
        wrong_type(Type::String, type());
    }
    return std::get<std::string>(storage_);
}

const Value::Array& Value::as_array() const {
    if (!is_array()) {
        wrong_type(Type::Array, type());
    }
    return std::get<Array>(storage_);
}

Value::Array& Value::as_array() {
    if (!is_array()) {
        wrong_type(Type::Array, type());
    }
    return std::get<Array>(storage_);
}

const Value::Object& Value::as_object() const {
    if (!is_object()) {
        wrong_type(Type::Object, type());
    }
    return std::get<Object>(storage_);
}

Value::Object& Value::as_object() {
    if (!is_object()) {
        wrong_type(Type::Object, type());
    }
    return std::get<Object>(storage_);
}

std::size_t Value::size() const {
    if (is_array()) {
        return std::get<Array>(storage_).size();
    }
    if (is_object()) {
        return std::get<Object>(storage_).size();
    }
    wrong_type(Type::Array, type());
}

const Value& Value::at(std::size_t index) const {
    const Array& items = as_array();
    if (index >= items.size()) {
        throw std::out_of_range("JSON array index " + std::to_string(index) + " is out of range");
    }
    return items[index];
}

Value& Value::at(std::size_t index) {
    Array& items = as_array();
    if (index >= items.size()) {
        throw std::out_of_range("JSON array index " + std::to_string(index) + " is out of range");
    }
    return items[index];
}

const Value* Value::find(std::string_view key) const {
    const Object& fields = as_object();
    const auto found = fields.find(key);
    return found == fields.end() ? nullptr : &found->second;
}

Value* Value::find(std::string_view key) {
    Object& fields = as_object();
    const auto found = fields.find(key);
    return found == fields.end() ? nullptr : &found->second;
}

const Value& Value::at(std::string_view key) const {
    const Value* found = find(key);
    if (found == nullptr) {
        throw std::out_of_range("JSON object has no member '" + std::string(key) + "'");
    }
    return *found;
}

Value& Value::set(std::string_view key, Value value) {
    as_object()[std::string(key)] = std::move(value);
    return *this;
}

Value Value::parse(std::string_view text) {
    if (!is_valid_utf8(text)) {
        throw ParseError("input is not well-formed UTF-8", 0);
    }
    Parser parser(text);
    return parser.parse_document();
}

// ---------------------------------------------------------------------------
// equality
// ---------------------------------------------------------------------------

bool equal(const Value& left, const Value& right) {
    const bool both_numbers = left.is_number() && right.is_number();
    if (both_numbers) {
        return left.as_number() == right.as_number();
    }
    if (left.type() != right.type()) {
        return false;
    }
    switch (left.type()) {
        case Value::Type::Null:
            return true;
        case Value::Type::Boolean:
            return left.as_bool() == right.as_bool();
        case Value::Type::String:
            return left.as_string() == right.as_string();
        case Value::Type::Array:
            return left.as_array() == right.as_array();
        case Value::Type::Object:
            return left.as_object() == right.as_object();
        case Value::Type::Integer:
        case Value::Type::Number:
            return false;  // only reached when exactly one side is a number
    }
    return false;
}

// ---------------------------------------------------------------------------
// number spelling
// ---------------------------------------------------------------------------

std::string format_double(double value) {
    if (value == 0.0) {
        return std::signbit(value) ? "-0.0" : "0.0";
    }
    if (!std::isfinite(value)) {
        throw TypeError("a non-finite number has no JSON spelling");
    }
    const bool negative = value < 0.0;
    const double magnitude = negative ? -value : value;
    char buffer[64];
    const auto [end, error] =
        std::to_chars(buffer, buffer + sizeof(buffer), magnitude, std::chars_format::scientific);
    if (error != std::errc{}) {
        throw TypeError("cannot serialize a non-finite number as JSON");
    }
    // "d.ddddde±dd" -> shortest digit string and the decimal point position.
    const std::string_view text(buffer, static_cast<std::size_t>(end - buffer));
    const std::size_t exponent_at = text.find('e');
    std::string digits;
    for (const char digit : text.substr(0, exponent_at)) {
        if (digit != '.') {
            digits.push_back(digit);
        }
    }
    const int exponent = std::stoi(std::string(text.substr(exponent_at + 1)));
    const int point_position = exponent + 1;  // value == 0.<digits> * 10^point_position

    std::string out;
    if (negative) {
        out.push_back('-');
    }
    // CPython's repr() switches to exponent notation below 1e-4 and from 1e16 upwards.
    if (point_position <= -4 || point_position > 16) {
        out.push_back(digits[0]);
        if (digits.size() > 1) {
            out.push_back('.');
            out.append(digits, 1, std::string::npos);
        }
        char exponent_text[16];
        const int printed = exponent >= 0
                                ? std::snprintf(exponent_text, sizeof(exponent_text), "e+%02d",
                                                exponent)
                                : std::snprintf(exponent_text, sizeof(exponent_text), "e-%02d",
                                                -exponent);
        out.append(exponent_text, static_cast<std::size_t>(printed));
        return out;
    }
    const int length = static_cast<int>(digits.size());
    if (point_position <= 0) {
        out += "0.";
        out.append(static_cast<std::size_t>(-point_position), '0');
        out += digits;
    } else if (point_position >= length) {
        out += digits;
        out.append(static_cast<std::size_t>(point_position - length), '0');
        out += ".0";
    } else {
        out.append(digits, 0, static_cast<std::size_t>(point_position));
        out.push_back('.');
        out.append(digits, static_cast<std::size_t>(point_position), std::string::npos);
    }
    return out;
}

std::string canonical(const Value& value) {
    std::string out;
    Writer(out, 0).write(value, 0);
    return out;
}

std::string pretty(const Value& value, int indent) {
    std::string out;
    Writer(out, indent > 0 ? indent : 0).write(value, 0);
    return out;
}

}  // namespace wsim::engine::json
