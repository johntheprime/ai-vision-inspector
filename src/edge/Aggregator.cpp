#include "Aggregator.hpp"

#include <algorithm>
#include <cmath>
#include <numeric>
#include <sstream>
#include <string>

namespace edge {

Aggregator::Aggregator(Thresholds thresholds, std::uint32_t top_k, std::uint32_t model_version)
    : thresholds_(thresholds), top_k_(top_k), model_version_(model_version) {}

UnitResult Aggregator::decide(const Image& image, const std::vector<Tile>& tiles,
                              const std::vector<TileScores>& scores) const {
    UnitResult result;
    result.sequence = image.sequence;
    result.camera_id = image.camera_id;
    result.timestamp_ns = image.timestamp_ns;
    result.thresholds = thresholds_;
    result.model_version = model_version_;
    result.tile_scores = scores;

    if (scores.empty()) {
        result.decision = Decision::Unknown;
        result.reason = "no tiles scored";
        return result;
    }

    const float eps = 1e-6f;
    const float contamination_limit = std::max(thresholds_.contamination, eps);
    const float flaw_limit = std::max(thresholds_.flaw, eps);
    const float anomaly_limit = std::max(thresholds_.anomaly, eps);

    float max_contamination = 0.0f;
    float max_flaw = 0.0f;
    float max_anomaly = 0.0f;
    std::size_t contamination_tile = 0;
    std::size_t flaw_tile = 0;
    std::size_t anomaly_tile = 0;
    std::vector<float> risk(scores.size(), 0.0f);

    for (std::size_t i = 0; i < scores.size(); ++i) {
        if (scores[i].contamination > max_contamination) {
            max_contamination = scores[i].contamination;
            contamination_tile = i;
        }
        if (scores[i].flaw > max_flaw) {
            max_flaw = scores[i].flaw;
            flaw_tile = i;
        }
        if (scores[i].anomaly > max_anomaly) {
            max_anomaly = scores[i].anomaly;
            anomaly_tile = i;
        }
        risk[i] = std::max({scores[i].contamination / contamination_limit,
                            scores[i].flaw / flaw_limit,
                            scores[i].anomaly / anomaly_limit});
    }

    std::vector<std::uint32_t> order(scores.size());
    std::iota(order.begin(), order.end(), 0U);
    std::partial_sort(order.begin(), order.begin() + std::min<std::size_t>(top_k_, order.size()), order.end(),
                      [&risk](std::uint32_t a, std::uint32_t b) { return risk[a] > risk[b]; });
    const auto keep = std::min<std::size_t>(top_k_, order.size());
    result.top_tiles.assign(order.begin(), order.begin() + keep);

    const bool has_contamination = max_contamination > thresholds_.contamination;
    const bool has_flaw = max_flaw > thresholds_.flaw;
    const bool has_anomaly = max_anomaly > thresholds_.anomaly;
    const bool reject = has_contamination || has_flaw || has_anomaly;

    const float worst_ratio = std::max({max_contamination / contamination_limit,
                                        max_flaw / flaw_limit,
                                        max_anomaly / anomaly_limit});
    result.confidence = clamp01(std::abs(worst_ratio - 1.0f));
    result.decision = reject ? Decision::Fail : Decision::Pass;

    if (!reject) {
        result.reason = "all tile scores below thresholds";
        return result;
    }

    const auto add_detail = [&](const char* type, float score, float threshold,
                                std::size_t tile) {
        DefectDetail detail;
        detail.type = type;
        detail.score = score;
        detail.threshold = threshold;
        detail.tile_index = static_cast<std::uint32_t>(tile);
        if (tile < tiles.size()) detail.tile_rect = tiles[tile].rect;

        std::ostringstream explanation;
        explanation << type << " " << score << " > " << threshold
                    << " at tile " << tile;
        if (tile < tiles.size()) {
            const auto& rect = tiles[tile].rect;
            explanation << " rect=[" << rect.x << ',' << rect.y << ','
                        << rect.width << ',' << rect.height << ']';
        }
        detail.reason = explanation.str();
        result.defect_details.push_back(detail);
    };

    std::string reason;
    if (has_contamination) {
        reason += "contamination " + std::to_string(max_contamination) + " > " +
                  std::to_string(thresholds_.contamination);
        add_detail("contamination", max_contamination, thresholds_.contamination, contamination_tile);
    }
    if (has_flaw) {
        if (!reason.empty()) reason += "; ";
        reason += "surface flaw " + std::to_string(max_flaw) + " > " +
                  std::to_string(thresholds_.flaw);
        add_detail("flaw", max_flaw, thresholds_.flaw, flaw_tile);
    }
    if (has_anomaly) {
        if (!reason.empty()) reason += "; ";
        reason += "anomaly " + std::to_string(max_anomaly) + " > " +
                  std::to_string(thresholds_.anomaly);
        add_detail("anomaly", max_anomaly, thresholds_.anomaly, anomaly_tile);
    }
    result.reason = reason;
    return result;
}

}  // namespace edge
