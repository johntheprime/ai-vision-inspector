#include "Sha256.hpp"

#include <array>
#include <cstdint>
#include <iomanip>
#include <sstream>
#include <vector>

namespace edge {
namespace {

constexpr std::array<std::uint32_t, 64> kRoundConstants{
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

inline std::uint32_t rotr(std::uint32_t value, unsigned bits) {
    return (value >> bits) | (value << (32 - bits));
}

std::array<std::uint8_t, 32> sha256Bytes(const std::string& data) {
    std::array<std::uint32_t, 8> state{
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};

    std::vector<std::uint8_t> message(data.begin(), data.end());
    const std::uint64_t bit_length = static_cast<std::uint64_t>(data.size()) * 8ULL;
    message.push_back(0x80);
    while ((message.size() % 64) != 56) message.push_back(0);
    for (int shift = 56; shift >= 0; shift -= 8) {
        message.push_back(static_cast<std::uint8_t>((bit_length >> shift) & 0xff));
    }

    std::array<std::uint32_t, 64> w{};
    for (std::size_t offset = 0; offset < message.size(); offset += 64) {
        for (std::size_t i = 0; i < 16; ++i) {
            const auto base = offset + i * 4;
            w[i] = (static_cast<std::uint32_t>(message[base]) << 24) |
                   (static_cast<std::uint32_t>(message[base + 1]) << 16) |
                   (static_cast<std::uint32_t>(message[base + 2]) << 8) |
                   static_cast<std::uint32_t>(message[base + 3]);
        }
        for (std::size_t i = 16; i < 64; ++i) {
            const auto s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            const auto s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }

        auto a = state[0], b = state[1], c = state[2], d = state[3];
        auto e = state[4], f = state[5], g = state[6], h = state[7];
        for (std::size_t i = 0; i < 64; ++i) {
            const auto s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
            const auto ch = (e & f) ^ (~e & g);
            const auto temp1 = h + s1 + ch + kRoundConstants[i] + w[i];
            const auto s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
            const auto maj = (a & b) ^ (a & c) ^ (b & c);
            const auto temp2 = s0 + maj;
            h = g;
            g = f;
            f = e;
            e = d + temp1;
            d = c;
            c = b;
            b = a;
            a = temp1 + temp2;
        }
        state[0] += a; state[1] += b; state[2] += c; state[3] += d;
        state[4] += e; state[5] += f; state[6] += g; state[7] += h;
    }

    std::array<std::uint8_t, 32> digest{};
    for (std::size_t i = 0; i < 8; ++i) {
        digest[i * 4] = static_cast<std::uint8_t>((state[i] >> 24) & 0xff);
        digest[i * 4 + 1] = static_cast<std::uint8_t>((state[i] >> 16) & 0xff);
        digest[i * 4 + 2] = static_cast<std::uint8_t>((state[i] >> 8) & 0xff);
        digest[i * 4 + 3] = static_cast<std::uint8_t>(state[i] & 0xff);
    }
    return digest;
}

std::string toHex(const std::array<std::uint8_t, 32>& bytes) {
    std::ostringstream output;
    output << std::hex << std::setfill('0');
    for (const auto byte : bytes) output << std::setw(2) << static_cast<int>(byte);
    return output.str();
}

}  // namespace

std::string sha256Hex(const std::string& data) {
    return toHex(sha256Bytes(data));
}

std::string hmacSha256Hex(const std::string& key, const std::string& data) {
    constexpr std::size_t block_size = 64;
    std::array<std::uint8_t, block_size> key_block{};
    if (key.size() > block_size) {
        const auto hashed = sha256Bytes(key);
        for (std::size_t i = 0; i < hashed.size(); ++i) key_block[i] = hashed[i];
    } else {
        for (std::size_t i = 0; i < key.size(); ++i) {
            key_block[i] = static_cast<std::uint8_t>(key[i]);
        }
    }

    std::string inner(block_size, '\0');
    std::string outer(block_size, '\0');
    for (std::size_t i = 0; i < block_size; ++i) {
        inner[i] = static_cast<char>(key_block[i] ^ 0x36);
        outer[i] = static_cast<char>(key_block[i] ^ 0x5c);
    }
    const auto inner_digest = sha256Bytes(inner + data);
    std::string inner_string(inner_digest.begin(), inner_digest.end());
    return toHex(sha256Bytes(outer + inner_string));
}

}  // namespace edge
