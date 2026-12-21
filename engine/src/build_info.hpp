// What kind of engine build this is, shared by the CLI and the run result.
#pragma once

#include <string_view>

#ifndef WSIM_HAS_NS3
/// 1 when the ns-3 baseline is linked (CMake option WSIM_WITH_NS3=ON), else 0.
#define WSIM_HAS_NS3 0
#endif

#ifndef WSIM_HAS_PARQUET
/// 1 when Materialized IR Parquet files can be read natively (WSIM_WITH_PARQUET=ON), else 0.
#define WSIM_HAS_PARQUET 0
#endif

namespace wsim::engine {

/// Name of the discrete-event substrate a build uses.
inline constexpr std::string_view kEngineVersion = "0.1.0";

/// True when the pinned ns-3 baseline provides the event clock and spectrum models.
constexpr bool has_ns3() noexcept { return WSIM_HAS_NS3 != 0; }

/// True when canonical Materialized IR Parquet files can be decoded natively.
constexpr bool has_parquet() noexcept { return WSIM_HAS_PARQUET != 0; }

/// `"ns-3.43"` or `"standalone-scaffold"`, reported in every run result and by `--version`.
inline constexpr std::string_view runtime_name() noexcept {
    return has_ns3() ? "ns-3.43" : "standalone-scaffold";
}

/// A warning every run result of a build without ns-3 carries.
inline constexpr std::string_view scaffold_warning() noexcept {
    return "standalone scaffold runtime: ns-3 is not linked, so results exercise the engine "
           "contracts (ModelFactory, IR readers, dual graph, adjudication chain) but are not "
           "physically validated";
}

}  // namespace wsim::engine
