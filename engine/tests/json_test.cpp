// json: strict parsing and CPython-compatible serialization.
#include <string>

#include "json.hpp"
#include "test_support.hpp"

namespace {

namespace json = wsim::engine::json;
using wsim::engine::json::Value;

WSIM_TEST(canonical_json_uses_the_python_float_spelling) {
    struct Case {
        const char* text;
        const char* canonical;
    };
    // Left: how a number may be spelled in a document. Right: how Python's json.dumps spells it.
    const Case cases[] = {
        {"1.0", "1.0"},
        {"-0.0", "-0.0"},
        {"0.1", "0.1"},
        {"0.1", "0.1"},
        {"1e16", "1e+16"},
        {"1000000000000000.0", "1000000000000000.0"},
        {"0.0001", "0.0001"},
        {"1e-5", "1e-05"},
        {"2.4e9", "2400000000.0"},
        {"5e-324", "5e-324"},
        {"1.7976931348623157e308", "1.7976931348623157e+308"},
        {"-174.0", "-174.0"},
        {"123456789012345678.0", "1.2345678901234568e+17"},
        {"1e21", "1e+21"},
    };
    for (const Case& item : cases) {
        CHECK_EQ(json::canonical(Value::parse(item.text)), item.canonical);
    }
}

WSIM_TEST(canonical_json_sorts_keys_and_removes_whitespace) {
    const Value value = Value::parse(R"({"b": [1, 2.5, "x"], "a": {"d": null, "c": true}})");
    CHECK_EQ(json::canonical(value), "{\"a\":{\"c\":true,\"d\":null},\"b\":[1,2.5,\"x\"]}");
    // Insertion order never matters, whichever side builds the object.
    Value built = Value::object();
    built.set("b", 1).set("a", 2);
    CHECK_EQ(json::canonical(built), "{\"a\":2,\"b\":1}");
}

WSIM_TEST(canonical_json_preserves_integer_precision) {
    // Beyond 2^53 a double could no longer hold this exactly; it must stay an integer.
    CHECK_EQ(json::canonical(Value::parse("9007199254740993")), "9007199254740993");
    CHECK_EQ(json::canonical(Value::parse("-9223372036854775808")), "-9223372036854775808");
    CHECK_THROWS(Value::parse("9223372036854775808"), json::ParseError);  // beyond int64
    CHECK_THROWS(Value::parse("1e999"), json::ParseError);  // beyond a finite double
}

WSIM_TEST(json_strings_round_trip_every_escape) {
    const Value value = Value::parse(
        R"({"quote":"\"","slash":"\\","control":"\n\t\u0001","unicode":"\u00e9\ud83d\ude00","del":"\u007f"})");
    CHECK_EQ(value.at("unicode").as_string(), "\xc3\xa9\xf0\x9f\x98\x80");
    CHECK_EQ(value.at("del").as_string(), "\x7f");
    CHECK_EQ(json::canonical(value),
             "{\"control\":\"\\n\\t\\u0001\",\"del\":\"\x7f\",\"quote\":\"\\\"\",\"slash\":\"\\\\\","
             "\"unicode\":\"\xc3\xa9\xf0\x9f\x98\x80\"}");
}

WSIM_TEST(json_parser_rejects_malformed_documents) {
    const char* malformed[] = {
        "",            "{\"a\":1,}",   "[1,2,]",   "{\"a\" 1}",   "01",       "1.",       "1e",
        "+1",          ".5",           "NaN",       "Infinity",   "{\"a\":}", "tru",      "\"\x01\"",
        "\"\\x\"",     "\"\\ud800\"",  "\"unterminated", "[1] 2", "{\"a\":0,\"a\":1,\"b\":}",
    };
    for (const char* text : malformed) {
        CHECK_THROWS(Value::parse(text), json::ParseError);
    }
    CHECK_THROWS(Value::parse(std::string("\xff\xfe", 2)), json::ParseError);  // invalid UTF-8
}

WSIM_TEST(json_parser_keeps_the_last_of_duplicate_keys) {
    CHECK_EQ(json::canonical(Value::parse("{\"a\": 1, \"a\": 2}")), "{\"a\":2}");
}

WSIM_TEST(json_parser_bounds_nesting_depth) {
    std::string deep;
    for (int index = 0; index < 300; ++index) {
        deep += "[";
    }
    CHECK_THROWS(Value::parse(deep + "0" + std::string(300, ']')), json::ParseError);
    CHECK_NO_THROW(Value::parse("[[[[[0]]]]]"));
}

WSIM_TEST(json_values_compare_across_integer_and_number) {
    CHECK(json::equal(Value::parse("1"), Value::parse("1.0")));
    CHECK(!json::equal(Value::parse("1"), Value::parse("2")));
    CHECK(!json::equal(Value::parse("1"), Value::parse("\"1\"")));
    CHECK(json::equal(Value::parse("{\"a\":[1,2]}"), Value::parse("{ \"a\": [1.0, 2.0] }")));
}

WSIM_TEST(json_pretty_printing_matches_json_dumps) {
    const std::string expected = R"({
  "a": [],
  "b": {},
  "c": [
    1,
    {
      "d": null
    }
  ]
}
)";
    const std::string pretty = json::pretty(Value::parse(R"({"a": [], "b": {}, "c": [1, {"d": null}]})"));
    CHECK_EQ(pretty + "\n", expected);
}

WSIM_TEST(json_accessors_report_type_mismatches) {
    const Value value = Value::parse(R"({"a": 1, "list": [10, 20]})");
    CHECK_EQ(value.at("a").as_number(), 1.0);
    CHECK_EQ(value.at("list").at(1).as_integer(), 20);
    CHECK(value.find("missing") == nullptr);
    CHECK_THROWS(value.at("missing"), std::out_of_range);
    CHECK_THROWS(value.at("list").at(2), std::out_of_range);
    CHECK_THROWS(value.at("a").as_string(), json::TypeError);
    CHECK_THROWS(value.at("a").as_array(), json::TypeError);
    CHECK_THROWS(Value::object_of({{"x", Value::array()}}).at("x").as_object(), json::TypeError);
}

WSIM_TEST(json_object_of_builds_sorted_objects) {
    const Value value = Value::object_of({{"b", 1}, {"a", "x"}});
    CHECK_EQ(json::canonical(value), "{\"a\":\"x\",\"b\":1}");
}

}  // namespace
