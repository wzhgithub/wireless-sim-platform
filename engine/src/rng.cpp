#include "rng.hpp"

#include <limits>
#include <stdexcept>
#include <string>

#include "sha256.hpp"

namespace wsim::engine {

namespace {

std::uint64_t split_mix_64(std::uint64_t& state) {
    std::uint64_t value = (state += 0x9E3779B97F4A7C15ULL);
    value = (value ^ (value >> 30U)) * 0xBF58476D1CE4E5B9ULL;
    value = (value ^ (value >> 27U)) * 0x94D049BB133111EBULL;
    return value ^ (value >> 31U);
}

std::uint64_t rotate_left(std::uint64_t value, unsigned bits) {
    return (value << bits) | (value >> (64U - bits));
}

}  // namespace

std::uint64_t derive_stream_seed(std::int64_t base_seed, std::string_view stream_key) {
    if (stream_key.empty()) {
        throw std::invalid_argument("stream_key must be a non-empty string");
    }
    const std::string key = std::to_string(base_seed) + ":" + std::string(stream_key);
    const Sha256Digest digest = sha256(key);
    std::uint64_t seed = 0;
    for (std::size_t index = 0; index < 8; ++index) {
        seed = (seed << 8U) | digest[index];
    }
    return seed;
}

DeterministicRng::DeterministicRng(std::uint64_t seed) {
    std::uint64_t mixer = seed;
    for (std::uint64_t& word : state_) {
        word = split_mix_64(mixer);
    }
    // xoshiro256** must never start from the all-zero state.
    if (state_[0] == 0 && state_[1] == 0 && state_[2] == 0 && state_[3] == 0) {
        state_[0] = 1;
    }
}

std::uint64_t DeterministicRng::next_u64() {
    const std::uint64_t result = rotate_left(state_[0] + state_[3], 23) + state_[0];
    const std::uint64_t temporary = state_[1] << 17U;
    state_[2] ^= state_[0];
    state_[3] ^= state_[1];
    state_[1] ^= state_[2];
    state_[0] ^= state_[3];
    state_[2] ^= temporary;
    state_[3] = rotate_left(state_[3], 45);
    return result;
}

std::int64_t DeterministicRng::integers(std::int64_t low, std::int64_t high) {
    if (low >= high) {
        throw std::invalid_argument("integers() needs low < high");
    }
    const std::uint64_t range = static_cast<std::uint64_t>(high - low);
    // Rejection sampling keeps the draw uniform over the range.
    const std::uint64_t limit = std::numeric_limits<std::uint64_t>::max() -
                                std::numeric_limits<std::uint64_t>::max() % range;
    std::uint64_t draw = 0;
    do {
        draw = next_u64();
    } while (draw >= limit);
    return low + static_cast<std::int64_t>(draw % range);
}

}  // namespace wsim::engine
