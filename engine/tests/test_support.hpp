// A dependency-free harness for the engine's self-tests.
//
// A test is a function registered with `WSIM_TEST`:
//
//     WSIM_TEST(canonical_json_sorts_keys) {
//         CHECK_EQ(wsim::engine::json::canonical(json::Value::parse(R"({"b": 1, "a": 2})")),
//                  R"({"a":2,"b":1})");
//     }
//
// `CHECK` records the file and line of the failure and lets the test continue; a test passes when
// it records no failure and throws no exception. The executable prints one line per failure and
// returns non-zero when any test failed.
#pragma once

#include <cmath>
#include <cstdio>
#include <exception>
#include <functional>
#include <string>
#include <string_view>
#include <vector>

#include "json.hpp"

namespace wsim_test {

struct Failure {
    std::string test;
    std::string file;
    int line = 0;
    std::string message;
};

inline std::vector<Failure>& failures() {
    static std::vector<Failure> registry;
    return registry;
}

inline std::string& current_test() {
    static std::string name;
    return name;
}

inline void record(const char* file, int line, std::string message) {
    failures().push_back({current_test(), file, line, std::move(message)});
}

inline bool almost_equal(double left, double right, double tolerance = 1e-9) {
    return std::abs(left - right) <= tolerance * std::max(1.0, std::abs(left)) ||
           (std::isnan(left) && std::isnan(right));
}

/// The member names of a JSON object, comma-joined in sorted order.
inline std::string member_names(const wsim::engine::json::Value& object) {
    std::string names;
    for (const auto& [key, value] : object.as_object()) {
        if (!names.empty()) {
            names += ",";
        }
        names += key;
    }
    return names;
}

inline int run_all(const std::vector<std::pair<std::string, void (*)()>>& tests) {
    for (const auto& [name, test] : tests) {
        current_test() = name;
        const std::size_t before = failures().size();
        try {
            test();
        } catch (const std::exception& error) {
            record(__FILE__, 0, std::string("unexpected exception: ") + error.what());
        } catch (...) {
            record(__FILE__, 0, "unexpected non-standard exception");
        }
        if (failures().size() == before) {
            std::printf("[ok]   %s\n", name.c_str());
        }
    }
    std::printf("%zu tests, %zu failures\n", tests.size(), failures().size());
    for (const Failure& failure : failures()) {
        std::printf("[fail] %s (%s:%d): %s\n", failure.test.c_str(), failure.file.c_str(),
                    failure.line, failure.message.c_str());
    }
    return failures().empty() ? 0 : 1;
}

}  // namespace wsim_test

#define WSIM_TEST(name)                                                       \
    void name();                                                              \
    const bool name##_registered = wsim_test::register_test(#name, name);     \
    void name()

#define WSIM_TESTS_MAIN                                                   \
    int main() {                                                          \
        return wsim_test::run_all(wsim_test::tests());                    \
    }

#define CHECK(condition)                                                             \
    do {                                                                             \
        if (!(condition)) {                                                          \
            ::wsim_test::record(__FILE__, __LINE__, "CHECK(" #condition ") failed"); \
        }                                                                            \
    } while (false)

#define CHECK_EQ(actual, expected)                                                      \
    do {                                                                                \
        if (!((actual) == (expected))) {                                                \
            ::wsim_test::record(__FILE__, __LINE__,                                     \
                                "CHECK_EQ(" #actual ", " #expected ") failed");         \
        }                                                                               \
    } while (false)

#define CHECK_NEAR(actual, expected, tolerance)                                         \
    do {                                                                                \
        if (!::wsim_test::almost_equal((actual), (expected), (tolerance))) {            \
            ::wsim_test::record(__FILE__, __LINE__,                                     \
                                "CHECK_NEAR(" #actual ", " #expected ") failed");       \
        }                                                                               \
    } while (false)

/// The statement must throw `EngineError` carrying `expected_code`. (The parameter is not named
/// `code`, so a member call such as `error.code()` in the statement is left alone.)
#define CHECK_THROWS_CODE(statement, expected_code)                                     \
    do {                                                                                \
        bool wsim_thrown_ = false;                                                      \
        try {                                                                           \
            statement;                                                                  \
        } catch (const ::wsim::engine::EngineError& wsim_error_) {                      \
            wsim_thrown_ = true;                                                        \
            if (std::string_view(wsim_error_.code()) != std::string_view(expected_code)) { \
                ::wsim_test::record(__FILE__, __LINE__,                                 \
                                    "wrong error code: " + wsim_error_.code());         \
            }                                                                           \
        }                                                                               \
        if (!wsim_thrown_) {                                                            \
            ::wsim_test::record(__FILE__, __LINE__, "expected an EngineError");         \
        }                                                                               \
    } while (false)

/// The statement must throw `error_type`.
#define CHECK_THROWS(statement, error_type)                                             \
    do {                                                                                \
        bool wsim_thrown_ = false;                                                      \
        try {                                                                           \
            statement;                                                                  \
        } catch (const error_type&) {                                                   \
            wsim_thrown_ = true;                                                        \
        } catch (...) {                                                                 \
        }                                                                               \
        if (!wsim_thrown_) {                                                            \
            ::wsim_test::record(__FILE__, __LINE__, "expected " #error_type);           \
        }                                                                               \
    } while (false)

/// The statement must complete without throwing.
#define CHECK_NO_THROW(statement)                                                       \
    do {                                                                                \
        try {                                                                           \
            statement;                                                                  \
        } catch (const std::exception& wsim_error_) {                                   \
            ::wsim_test::record(__FILE__, __LINE__,                                     \
                                std::string("unexpected exception: ") +                 \
                                    wsim_error_.what());                                \
        }                                                                               \
    } while (false)

namespace wsim_test {

inline std::vector<std::pair<std::string, void (*)()>>& tests() {
    static std::vector<std::pair<std::string, void (*)()>> registry;
    return registry;
}

inline bool register_test(std::string_view name, void (*test)()) {
    tests().emplace_back(name, test);
    return true;
}

}  // namespace wsim_test
