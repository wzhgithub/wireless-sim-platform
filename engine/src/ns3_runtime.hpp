// What a build linked against the ns-3 baseline adds to the standalone runtime.
//
// The core never includes an ns-3 header. When `WSIM_WITH_NS3=ON`, `make_ns3_runtime` returns an
// implementation (src/ns3/ns3_runtime.cpp) that mirrors the scenario into an ns-3 world — one
// ns-3 node per HeterogeneousNode with its position, an ns-3 antenna model per Radio Interface,
// and an ns-3 spectrum channel carrying the propagation loss model — and the runtime delegates
// to it: the chain's path loss and built-in antenna gains come from ns-3, and the ns-3 event
// clock advances in step with the engine's. Without ns-3 the factory returns `nullptr` and the
// dependency-free models are used.
#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string_view>

#include "scenario.hpp"

namespace wsim::engine {

class Ns3Runtime {
  public:
    virtual ~Ns3Runtime() = default;

    /// Advance the ns-3 event clock to `time_s` (never backwards).
    virtual void run_until(double time_s) = 0;

    /// Release ns-3's process-wide simulator state. Safe to call more than once.
    virtual void shutdown() = 0;

    /// Gain in dBi of the ns-3 antenna model mounted on `node`'s `interface` Radio Interface,
    /// towards the direction (theta from +z, phi from +x) given in degrees.
    virtual double antenna_gain_db(std::size_t node, std::string_view interface, double theta_deg,
                                   double phi_deg) const = 0;

    /// Path loss in dB between two positions, as ns-3's propagation loss model computes it.
    virtual double path_loss_db(const Vec3& from, const Vec3& to) const = 0;
};

/// The ns-3 runtime for `scenario`, or `nullptr` in a build without ns-3.
std::unique_ptr<Ns3Runtime> make_ns3_runtime(const BuiltScenario& scenario, std::int64_t seed);

}  // namespace wsim::engine
