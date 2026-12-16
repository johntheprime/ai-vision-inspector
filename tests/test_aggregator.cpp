#include "Aggregator.hpp"
#include "test_support.hpp"

using namespace edge;

int main() {
    Image image;
    image.sequence = 1;
    image.camera_id = "SIM-CAM-01";
    image.timestamp_ns = nowNs();

    std::vector<Tile> tiles(3);
    for (std::size_t i = 0; i < tiles.size(); ++i) {
        tiles[i].index = static_cast<std::uint32_t>(i);
        tiles[i].rect = Rect{static_cast<std::uint32_t>(i * 100), 0, 96, 80};
    }

    Aggregator aggregator(Thresholds{0.5f, 0.5f, 0.6f}, 2, 9);

    const std::vector<TileScores> clean(3, TileScores{0.1f, 0.1f, 0.1f});
    const auto clean_result = aggregator.decide(image, tiles, clean);
    EDGE_CHECK(clean_result.decision == Decision::Pass);
    EDGE_CHECK(clean_result.model_version == 9);
    EDGE_CHECK(clean_result.top_tiles.size() == 2);
    EDGE_CHECK(!clean_result.reason.empty());
    EDGE_CHECK(clean_result.camera_id == "SIM-CAM-01");
    EDGE_CHECK(clean_result.defect_details.empty());

    auto defective = clean;
    defective[1].contamination = 0.9f;
    const auto defective_result = aggregator.decide(image, tiles, defective);
    EDGE_CHECK(defective_result.decision == Decision::Fail);
    EDGE_CHECK(defective_result.top_tiles.front() == 1);
    EDGE_CHECK(defective_result.reason.find("contamination") != std::string::npos);
    EDGE_CHECK(defective_result.defect_details.size() == 1);
    EDGE_CHECK(defective_result.defect_details[0].type == "contamination");
    EDGE_CHECK(defective_result.defect_details[0].tile_index == 1);
    EDGE_CHECK(defective_result.defect_details[0].tile_rect.x == 100);
    EDGE_CHECK(defective_result.defect_details[0].reason.find("rect=") != std::string::npos);

    auto mixed = clean;
    mixed[0].flaw = 0.8f;
    mixed[2].anomaly = 0.95f;
    const auto mixed_result = aggregator.decide(image, tiles, mixed);
    EDGE_CHECK(mixed_result.defect_details.size() == 2);
    EDGE_CHECK(mixed_result.defect_details[0].type == "flaw");
    EDGE_CHECK(mixed_result.defect_details[1].type == "anomaly");

    const auto empty_result = aggregator.decide(image, {}, {});
    EDGE_CHECK(empty_result.decision == Decision::Unknown);
    EDGE_CHECK(empty_result.reason == "no tiles scored");

    return edge::test::report("test_aggregator");
}
