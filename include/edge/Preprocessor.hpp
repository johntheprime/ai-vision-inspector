#pragma once

#include "Types.hpp"

#include <cstdint>
#include <vector>

namespace edge {

class Preprocessor {
public:
    Preprocessor(std::uint32_t tile_size, std::uint32_t stride);

    std::vector<Tile> tile(const Image& image) const;
    std::uint32_t tileSize() const { return tile_size_; }
    std::uint32_t stride() const { return stride_; }

private:
    std::uint32_t tile_size_;
    std::uint32_t stride_;
};

}  // namespace edge
