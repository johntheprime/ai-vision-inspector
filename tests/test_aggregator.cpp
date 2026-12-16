#include "Aggregator.hpp"
#include "test_support.hpp"

using namespace edge;

int main() {
    Image image;
    image.sequence = 1;
    image.timestamp_ns = nowNs();

    Aggregator aggregator(Thresholds{0.5f, 0.5f, 0.6f}, 2, 9);

    const std::vector<TileScores> clean(3, TileScores{0.1f, 0.1f, 0.1f});
    const auto clean_result = aggregator.decide(image, clean);
    EDGE_CHECK(clean_result.decision == Decision::Pass);
    EDGE_CHECK(clean_result.model_version == 9);
    EDGE_CHECK(clean_result.top_tiles.size() == 2);
    EDGE_CHECK(!clean_result.reason.empty());

    auto defective = clean;
    defective[1].contamination = 0.9f;
    const auto defective_result = aggregator.decide(image, defective);
    EDGE_CHECK(defective_result.decision == Decision::Fail);
    EDGE_CHECK(defective_result.top_tiles.front() == 1);
    EDGE_CHECK(defective_result.reason.find("contamination") != std::string::npos);

    const auto empty_result = aggregator.decide(image, {});
    EDGE_CHECK(empty_result.decision == Decision::Unknown);
    EDGE_CHECK(empty_result.reason == "no tiles scored");

    return edge::test::report("test_aggregator");
}
