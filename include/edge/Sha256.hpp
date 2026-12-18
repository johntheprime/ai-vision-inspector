#pragma once

#include <string>

namespace edge {

// Lowercase hex SHA-256 of the input bytes.
std::string sha256Hex(const std::string& data);

// Lowercase hex HMAC-SHA256 (RFC 2104). Used for edge e-signatures of
// human dispositions; central services use the same construction in Python.
std::string hmacSha256Hex(const std::string& key, const std::string& data);

}  // namespace edge
