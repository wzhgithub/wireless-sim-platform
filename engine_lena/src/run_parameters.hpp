// run_parameters.hpp — what a run asks of the models the engine has of its own.
//
// The scenario declares these in the parameters of its propagation model, prop.nr_38901.v1 (see
// manifest.hpp): the TR 38.901 scenario, the OFDMA scheduler, and the three parameters of the 3GPP
// event A3 handover. They are read here, where nothing of ns-3 is needed, so that the reading is
// the same wherever the engine runs and can be checked on its own.

#pragma once

#include <cmath>
#include <string>

#include "protocol.hpp"

namespace wsim_lena {

/// What a run asks of the models the engine has of its own. The defaults are those the engine
/// uses when the scenario declares nothing.
struct RunParameters {
  std::string scenario = "UMa";  // the TR 38.901 scenario: UMa, UMi or RMa
  std::string scheduler = "RR";  // the OFDMA scheduler: RR, PF or MR
  double hysteresis_db = 3.0;
  double time_to_trigger_s = 0.256;
  double handover_min_time_of_stay_s = 0.0;
};

/// Refuse a handover configuration the event A3 algorithm cannot be given.
///
/// Throws EngineError with ENGINE_PREPARE_FAILED.
inline void check_handover_values(const RunParameters& parameters) {
  if (!(parameters.hysteresis_db >= -15.0 && parameters.hysteresis_db <= 15.0)) {
    throw EngineError(
        error_code::kPrepareFailed,
        "the hysteresis of event A3 is between -15 dB and 15 dB",
        Json::object().set("hysteresis_db", parameters.hysteresis_db));
  }
  if (!(parameters.time_to_trigger_s >= 0.0) ||
      !(parameters.handover_min_time_of_stay_s >= 0.0)) {
    throw EngineError(
        error_code::kPrepareFailed,
        "the time to trigger and the minimum time of stay of a handover are not negative",
        Json::object()
            .set("time_to_trigger_s", parameters.time_to_trigger_s)
            .set("handover_min_time_of_stay_s", parameters.handover_min_time_of_stay_s));
  }
}

/// Read the parameters of a run: ``defaults``, with what ``propagation`` declares in its ``params``.
///
/// ``propagation`` is the propagation model of the scenario's environment. A parameter it does
/// not name keeps its default. One it names must be a finite number, or (for the scenario and the
/// scheduler) a string; anything else is refused as a request that cannot be served. The handover
/// parameters are checked here, so that a value the algorithm cannot be given is refused before
/// the network is built.
inline RunParameters read_run_parameters(const Json& propagation, const RunParameters& defaults) {
  RunParameters read = defaults;
  const Json* params = propagation.find("params");
  if (params == nullptr || params->is_null()) {
    return read;
  }
  if (!params->is_object()) {
    throw EngineError(
        error_code::kSchemaValidation, "the parameters of the propagation model are an object");
  }
  const auto declared = [params](const char* name) -> const Json* {
    const Json* value = params->find(name);
    return value == nullptr || value->is_null() ? nullptr : value;
  };
  const auto text = [&](const char* name, std::string& target) {
    if (const Json* value = declared(name); value != nullptr) {
      if (!value->is_string()) {
        throw EngineError(error_code::kSchemaValidation, std::string("'") + name + "' is a string",
                          Json::object().set(name, *value));
      }
      target = value->as_string();
    }
  };
  const auto number = [&](const char* name, double& target) {
    if (const Json* value = declared(name); value != nullptr) {
      if (!value->is_number() || !std::isfinite(value->as_number())) {
        throw EngineError(error_code::kSchemaValidation,
                          std::string("'") + name + "' is a finite number",
                          Json::object().set(name, *value));
      }
      target = value->as_number();
    }
  };
  text("scenario", read.scenario);
  text("scheduler", read.scheduler);
  number("hysteresis_db", read.hysteresis_db);
  number("time_to_trigger_s", read.time_to_trigger_s);
  number("handover_min_time_of_stay_s", read.handover_min_time_of_stay_s);
  check_handover_values(read);
  return read;
}

}  // namespace wsim_lena
