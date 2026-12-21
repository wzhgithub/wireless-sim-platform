// Deterministic, isolated random streams for the engine (AGENTS.md rule 2).
//
// A stream is identified by `(base_seed, stream_key)` and seeded exactly like the Python side
// (`wsim.store.rng.derive_stream_seed`): the first eight bytes of
// `sha256("{base_seed}:{stream_key}")`, read big-endian. Every stream therefore draws from a
// seed that does not depend on how many draws other streams have made, so adding, removing or
// reordering streams never shifts an existing one.
//
// The generator itself (xoshiro256**) is engine-specific: the Python reference engine draws
// from NumPy's PCG64, so the two engines are compared by semantic equivalence, never bit for
// bit (ADR-0009). Reproducibility is per engine: the same seed and stream keys give the same
// sequence on every run and on every architecture.
#pragma once

#include <cstdint>
#include <string_view>

namespace wsim::engine {

/// The 64-bit seed of stream `stream_key` under `base_seed`.
/// @throws std::invalid_argument when `stream_key` is empty.
std::uint64_t derive_stream_seed(std::int64_t base_seed, std::string_view stream_key);

class DeterministicRng {
  public:
    /// The stream `(base_seed, stream_key)` of the platform's allocation rule.
    DeterministicRng(std::int64_t base_seed, std::string_view stream_key)
        : DeterministicRng(derive_stream_seed(base_seed, stream_key)) {}

    explicit DeterministicRng(std::uint64_t seed);

    /// Next value of the raw 64-bit sequence.
    std::uint64_t next_u64();

    /// Uniform in `[0, 1)` with 53 bits of resolution.
    double random() { return static_cast<double>(next_u64() >> 11U) * 0x1.0p-53; }

    /// Uniform in `[low, high)`.
    double uniform(double low, double high) { return low + (high - low) * random(); }

    /// Uniform integer in `[low, high)`.
    std::int64_t integers(std::int64_t low, std::int64_t high);

  private:
    std::uint64_t state_[4];
};

}  // namespace wsim::engine
