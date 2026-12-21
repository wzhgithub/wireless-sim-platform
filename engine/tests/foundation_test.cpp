// sha256, the deterministic RNG allocation rule, and the JSON Schema checker.
#include <string>

#include "json_schema.hpp"
#include "rng.hpp"
#include "sha256.hpp"
#include "test_support.hpp"

namespace {

namespace json = wsim::engine::json;
using wsim::engine::json::Value;

WSIM_TEST(sha256_matches_the_published_vectors) {
    CHECK_EQ(wsim::engine::sha256_hex(""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    CHECK_EQ(wsim::engine::sha256_hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    CHECK_EQ(wsim::engine::sha256_hex("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
             "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
    // One million 'a' exercises every block path (full blocks, the 0x80 byte, the length tail).
    CHECK_EQ(wsim::engine::sha256_hex(std::string(1'000'000, 'a')),
             "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
}

WSIM_TEST(stream_seeds_follow_the_platform_sha256_rule) {
    // Golden values computed by wsim.store.rng.derive_stream_seed on the same inputs.
    CHECK_EQ(wsim::engine::derive_stream_seed(42, "phy/crc"), 14480888212713714815ULL);
    CHECK_EQ(wsim::engine::derive_stream_seed(42, "traffic/flow-00"), 10825117297478849121ULL);
    CHECK_EQ(wsim::engine::derive_stream_seed(0, "x"), 15838549821452497134ULL);
    CHECK_EQ(wsim::engine::derive_stream_seed(-7, "jam/red"), 5739242756819204679ULL);
    CHECK_THROWS(wsim::engine::derive_stream_seed(42, ""), std::invalid_argument);
}

WSIM_TEST(rng_streams_are_reproducible_and_independent) {
    wsim::engine::DeterministicRng first(42, "phy/crc");
    wsim::engine::DeterministicRng again(42, "phy/crc");
    wsim::engine::DeterministicRng other(42, "phy/other");
    for (int index = 0; index < 64; ++index) {
        CHECK_EQ(first.next_u64(), again.next_u64());
    }
    CHECK(first.next_u64() != other.next_u64());

    wsim::engine::DeterministicRng stream(42, "phy/crc");
    for (int index = 0; index < 1000; ++index) {
        const double draw = stream.random();
        CHECK(draw >= 0.0 && draw < 1.0);
        const double scaled = stream.uniform(-2.0, 3.0);
        CHECK(scaled >= -2.0 && scaled < 3.0);
        const auto integer = stream.integers(-3, 5);
        CHECK(integer >= -3 && integer < 5);
    }
    CHECK_THROWS(stream.integers(5, 5), std::invalid_argument);
}

WSIM_TEST(json_schema_reports_the_first_violation_with_its_path) {
    const Value schema = Value::parse(R"({
      "type": "object",
      "properties": {
        "rate_pps": {"type": "number", "exclusiveMinimum": 0.0, "maximum": 1000.0},
        "name": {"type": "string", "minLength": 2, "enum": ["ab", "cdef"]},
        "mode": {"type": ["string", "null"]},
        "tags": {"type": "array", "items": {"type": "integer"}}
      },
      "required": ["rate_pps"],
      "additionalProperties": false
    })");

    CHECK(!wsim::engine::json_schema::validate(Value::parse("{\"rate_pps\": 10.0}"), schema));
    CHECK(!wsim::engine::json_schema::validate(
        Value::parse(R"({"rate_pps": 10, "name": "cdef", "mode": null, "tags": [1, 2.0]})"),
        schema));  // 10 and 2.0 are integers to JSON Schema
    CHECK(!wsim::engine::json_schema::validate(Value::parse("{}"), Value::parse("true")));
    CHECK(wsim::engine::json_schema::validate(Value::parse("{}"), Value::parse("false")));

    const auto missing = wsim::engine::json_schema::validate(Value::parse("{}"), schema);
    CHECK(missing && missing->find("<root>: missing required member 'rate_pps'") != std::string::npos);

    const auto zero = wsim::engine::json_schema::validate(Value::parse(R"({"rate_pps": 0.0})"), schema);
    CHECK(zero && zero->find("<root>/rate_pps: must be > 0.0, found 0.0") != std::string::npos);

    const auto type = wsim::engine::json_schema::validate(Value::parse(R"({"rate_pps": "x"})"), schema);
    CHECK(type && type->find("<root>/rate_pps: expected a number, found a string") != std::string::npos);

    const auto extra =
        wsim::engine::json_schema::validate(Value::parse(R"({"rate_pps": 1.0, "oops": 1})"), schema);
    CHECK(extra && extra->find("<root>/oops: additional members are not allowed") != std::string::npos);

    const auto unlisted =
        wsim::engine::json_schema::validate(Value::parse("{\"rate_pps\": 1.0, \"name\": \"abc\"}"), schema);
    CHECK(unlisted && unlisted->find("<root>/name: must be one of") != std::string::npos);

    const auto short_name = wsim::engine::json_schema::validate(
        Value::parse("\"a\""), Value::parse(R"({"type": "string", "minLength": 2})"));
    CHECK(short_name && short_name->find("<root>: must be at least 2 characters long") != std::string::npos);

    const auto items =
        wsim::engine::json_schema::validate(Value::parse(R"({"rate_pps": 1.0, "tags": [1, "b"]})"), schema);
    CHECK(items && items->find("<root>/tags/1: expected an integer, found a string") != std::string::npos);

    // Annotations and unknown keywords never reject a value.
    CHECK(!wsim::engine::json_schema::validate(
        Value::parse("7"), Value::parse(R"({"type": "number", "description": "d", "$comment": "c", "format": "int32"})")));
}

WSIM_TEST(json_schema_supports_the_combinators) {
    const Value schema = Value::parse(R"({
      "anyOf": [{"type": "number"}, {"const": "auto"}],
      "not": {"enum": [13.0]}
    })");
    CHECK(!wsim::engine::json_schema::validate(Value::parse("1.5"), schema));
    CHECK(!wsim::engine::json_schema::validate(Value::parse("\"auto\""), schema));
    CHECK(wsim::engine::json_schema::validate(Value::parse("13.0"), schema));
    CHECK(wsim::engine::json_schema::validate(Value::parse("null"), schema));
}

}  // namespace
