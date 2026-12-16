#include "Preprocessor.hpp"
#include "test_support.hpp"

using namespace edge;

int main() {
    Image image;
    image.sequence = 7;
    image.width = 10;
    image.height = 10;
    image.channels = 1;
    image.data.resize(100);
    for (std::uint32_t y = 0; y < 10; ++y) {
        for (std::uint32_t x = 0; x < 10; ++x) {
            image.data[y * 10 + x] = static_cast<std::uint8_t>(x + y);
        }
    }

    Preprocessor preprocessor(6, 4);
    const auto tiles = preprocessor.tile(image);
    EDGE_CHECK(tiles.size() == 4);
    if (tiles.size() == 4) {
        EDGE_CHECK(tiles[0].rect.x == 0 && tiles[0].rect.y == 0);
        EDGE_CHECK(tiles[3].rect.x == 4 && tiles[3].rect.y == 4);
        EDGE_CHECK(tiles[0].data[0] == 0);
        EDGE_CHECK(tiles[3].data[0] == 8);
        EDGE_CHECK(tiles[3].sequence == 7);
        EDGE_CHECK(tiles[0].width == 6 && tiles[0].height == 6);
    }

    Image empty;
    EDGE_CHECK(preprocessor.tile(empty).empty());

    Image small;
    small.width = 3;
    small.height = 3;
    small.data.resize(9);
    EDGE_CHECK(preprocessor.tile(small).empty());

    return edge::test::report("test_preprocessor");
}
