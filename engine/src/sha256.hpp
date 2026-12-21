// SHA-256 for the engine's content digests and deterministic stream seeds.
#pragma once

#include <array>
#include <cstdint>
#include <string>
#include <string_view>

namespace wsim::engine {

using Sha256Digest = std::array<std::uint8_t, 32>;

/// The SHA-256 digest of `data`.
Sha256Digest sha256(std::string_view data);

/// The same digest as 64 lowercase hexadecimal characters
/// (the spelling of `wsim.contracts.models.sha256_bytes`).
std::string sha256_hex(std::string_view data);

}  // namespace wsim::engine
