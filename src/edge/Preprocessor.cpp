#include "Preprocessor.hpp"

#include <algorithm>

namespace edge {

Preprocessor::Preprocessor(std::uint32_t tile_size, std::uint32_t stride)
    : tile_size_(tile_size), stride_(stride == 0 ? tile_size : stride) {}

std::vector<Tile> Preprocessor::tile(const Image& image) const {
    std::vector<Tile> tiles;
    if (tile_size_ == 0 || image.data.empty()) return tiles;
    if (image.width < tile_size_ || image.height < tile_size_) return tiles;

    std::vector<std::uint32_t> xs;
    for (std::uint32_t x = 0; x + tile_size_ <= image.width; x += stride_) xs.push_back(x);
    if (xs.back() + tile_size_ != image.width) xs.push_back(image.width - tile_size_);

    std::vector<std::uint32_t> ys;
    for (std::uint32_t y = 0; y + tile_size_ <= image.height; y += stride_) ys.push_back(y);
    if (ys.back() + tile_size_ != image.height) ys.push_back(image.height - tile_size_);

    tiles.reserve(xs.size() * ys.size());
    std::uint32_t index = 0;

    for (const auto y : ys) {
        for (const auto x : xs) {
            Tile tile;
            tile.sequence = image.sequence;
            tile.index = index++;
            tile.rect = Rect{x, y, tile_size_, tile_size_};
            tile.width = tile_size_;
            tile.height = tile_size_;
            tile.data.resize(static_cast<std::size_t>(tile_size_) * tile_size_);

            for (std::uint32_t row = 0; row < tile_size_; ++row) {
                for (std::uint32_t col = 0; col < tile_size_; ++col) {
                    const auto source = (static_cast<std::size_t>(y + row) * image.width + (x + col)) * image.channels;
                    std::uint8_t value = 0;
                    if (image.channels == 1) {
                        value = image.data[source];
                    } else if (image.channels == 3) {
                        const auto r = static_cast<std::uint32_t>(image.data[source]);
                        const auto g = static_cast<std::uint32_t>(image.data[source + 1]);
                        const auto b = static_cast<std::uint32_t>(image.data[source + 2]);
                        value = static_cast<std::uint8_t>((77 * r + 150 * g + 29 * b) >> 8);
                    } else {
                        std::uint32_t sum = 0;
                        for (std::uint32_t c = 0; c < image.channels; ++c) sum += image.data[source + c];
                        value = static_cast<std::uint8_t>(sum / image.channels);
                    }
                    tile.data[static_cast<std::size_t>(row) * tile_size_ + col] = value;
                }
            }
            tiles.push_back(std::move(tile));
        }
    }

    return tiles;
}

}  // namespace edge
