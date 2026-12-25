// sha256.hpp — SHA-256 (FIPS 180-4) over the C++ standard library only.
//
// The engine reports the digest of every file it writes and checks the digest of every file it
// is given, so it needs SHA-256 and the image needs no crypto library for it. The digest of a
// known answer is checked against the platform's hashlib in tests/test_engine_lena.

#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <string>
#include <string_view>

namespace wsim_lena {

class Sha256 {
 public:
  Sha256() { reset(); }

  void reset() {
    state_[0] = 0x6a09e667;
    state_[1] = 0xbb67ae85;
    state_[2] = 0x3c6ef372;
    state_[3] = 0xa54ff53a;
    state_[4] = 0x510e527f;
    state_[5] = 0x9b05688c;
    state_[6] = 0x1f83d9ab;
    state_[7] = 0x5be0cd19;
    bits_ = 0;
    pending_ = 0;
  }

  void update(std::string_view data) {
    const auto* bytes = reinterpret_cast<const unsigned char*>(data.data());
    std::size_t remaining = data.size();
    bits_ += static_cast<std::uint64_t>(remaining) * 8U;
    while (remaining > 0) {
      const std::size_t taken = std::min(remaining, kBlockSize - pending_);
      std::memcpy(buffer_ + pending_, bytes, taken);
      pending_ += taken;
      bytes += taken;
      remaining -= taken;
      if (pending_ == kBlockSize) {
        compress(buffer_);
        pending_ = 0;
      }
    }
  }

  /// The 32 raw bytes of the digest. The object keeps its state, so this may be called again.
  std::string digest() const {
    Sha256 copy(*this);
    unsigned char pad = 0x80;
    copy.update(std::string_view(reinterpret_cast<const char*>(&pad), 1));
    const unsigned char zero = 0;
    while (copy.pending_ != kBlockSize - 8) {
      copy.update(std::string_view(reinterpret_cast<const char*>(&zero), 1));
    }
    unsigned char length[8];
    const std::uint64_t bits = bits_;  // the length before the padding was added
    for (int index = 0; index < 8; ++index) {
      length[index] = static_cast<unsigned char>(bits >> (56 - 8 * index));
    }
    copy.update(std::string_view(reinterpret_cast<const char*>(length), 8));
    std::string out(32, '\0');
    for (int index = 0; index < 8; ++index) {
      for (int shift = 0; shift < 4; ++shift) {
        out[static_cast<std::size_t>(4 * index + shift)] =
            static_cast<char>(copy.state_[index] >> (24 - 8 * shift));
      }
    }
    return out;
  }

  /// The digest as 64 lowercase hexadecimal characters.
  std::string hex() const {
    static const char* digits = "0123456789abcdef";
    const std::string raw = digest();
    std::string out;
    out.reserve(64);
    for (char byte : raw) {
      const auto value = static_cast<unsigned char>(byte);
      out += digits[value >> 4];
      out += digits[value & 0x0f];
    }
    return out;
  }

 private:
  static constexpr std::size_t kBlockSize = 64;

  static std::uint32_t rotr(std::uint32_t value, unsigned count) {
    return (value >> count) | (value << (32U - count));
  }

  void compress(const unsigned char* block) {
    static constexpr std::uint32_t k[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2};
    std::uint32_t w[64];
    for (int index = 0; index < 16; ++index) {
      const std::size_t offset = static_cast<std::size_t>(4 * index);
      w[index] = (static_cast<std::uint32_t>(block[offset]) << 24) |
                 (static_cast<std::uint32_t>(block[offset + 1]) << 16) |
                 (static_cast<std::uint32_t>(block[offset + 2]) << 8) |
                 static_cast<std::uint32_t>(block[offset + 3]);
    }
    for (int index = 16; index < 64; ++index) {
      const std::uint32_t s0 = rotr(w[index - 15], 7) ^ rotr(w[index - 15], 18) ^ (w[index - 15] >> 3);
      const std::uint32_t s1 = rotr(w[index - 2], 17) ^ rotr(w[index - 2], 19) ^ (w[index - 2] >> 10);
      w[index] = w[index - 16] + s0 + w[index - 7] + s1;
    }
    std::uint32_t a = state_[0];
    std::uint32_t b = state_[1];
    std::uint32_t c = state_[2];
    std::uint32_t d = state_[3];
    std::uint32_t e = state_[4];
    std::uint32_t f = state_[5];
    std::uint32_t g = state_[6];
    std::uint32_t h = state_[7];
    for (int index = 0; index < 64; ++index) {
      const std::uint32_t s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const std::uint32_t ch = (e & f) ^ (~e & g);
      const std::uint32_t t1 = h + s1 + ch + k[index] + w[index];
      const std::uint32_t s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const std::uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
      const std::uint32_t t2 = s0 + maj;
      h = g;
      g = f;
      f = e;
      e = d + t1;
      d = c;
      c = b;
      b = a;
      a = t1 + t2;
    }
    state_[0] += a;
    state_[1] += b;
    state_[2] += c;
    state_[3] += d;
    state_[4] += e;
    state_[5] += f;
    state_[6] += g;
    state_[7] += h;
  }

  std::uint32_t state_[8];
  std::uint64_t bits_;
  unsigned char buffer_[kBlockSize];
  std::size_t pending_;
};

inline std::string sha256_hex(std::string_view data) {
  Sha256 hash;
  hash.update(data);
  return hash.hex();
}

/// The SHA-256 of the file at ``path``, as 64 lowercase hexadecimal characters.
/// Throws std::runtime_error when the file cannot be read.
inline std::string sha256_file_hex(const std::string& path) {
  std::FILE* file = std::fopen(path.c_str(), "rb");
  if (file == nullptr) {
    throw std::runtime_error("cannot open '" + path + "' for reading");
  }
  Sha256 hash;
  char buffer[65536];
  std::size_t read = 0;
  while ((read = std::fread(buffer, 1, sizeof buffer, file)) > 0) {
    hash.update(std::string_view(buffer, read));
  }
  const bool failed = std::ferror(file) != 0;
  std::fclose(file);
  if (failed) {
    throw std::runtime_error("cannot read '" + path + "'");
  }
  return hash.hex();
}

}  // namespace wsim_lena
