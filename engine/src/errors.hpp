// The engine's single error type: a stable machine code, a message, and structured details.
#pragma once

#include <stdexcept>
#include <string>
#include <utility>

#include "json.hpp"

namespace wsim::engine {

/// Error codes reported by the engine. The CLI and the control protocol forward them verbatim.
namespace engine_error_code {
/// An input breaks a contract (plan digest mismatch, unknown primitive, invalid Materialized IR).
inline constexpr std::string_view kValidation = "ENGINE_VALIDATION_ERROR";
/// A request conflicts with the engine's current state (stepping backwards, unknown target).
inline constexpr std::string_view kState = "ENGINE_STATE_ERROR";
/// This engine build cannot serve the request (for example a Parquet IR without a Parquet reader).
inline constexpr std::string_view kUnsupported = "ENGINE_UNSUPPORTED";
inline constexpr std::string_view kInternal = "ENGINE_INTERNAL_ERROR";
}  // namespace engine_error_code

class EngineError : public std::runtime_error {
  public:
    explicit EngineError(std::string_view code, std::string message,
                         json::Value details = json::Value::object())
        : std::runtime_error(std::move(message)),
          code_(code),
          details_(details.is_object() ? std::move(details) : json::Value::object()) {}

    const std::string& code() const noexcept { return code_; }
    const json::Value& details() const noexcept { return details_; }

    /// `{"code": ..., "message": ..., "details": ...}` for stderr and protocol responses.
    json::Value to_json() const {
        json::Value error = json::Value::object();
        error.set("code", code_);
        error.set("message", std::string(what()));
        error.set("details", details_);
        return error;
    }

  private:
    std::string code_;
    json::Value details_;
};

}  // namespace wsim::engine
