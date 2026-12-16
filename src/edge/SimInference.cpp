#include "SimInference.hpp"
#include "Logger.hpp"

#include <algorithm>

namespace edge {

SimInference::SimInference(std::uint32_t initial_version) : version_(initial_version) {}

bool SimInference::load(const std::string& model_path, std::uint32_t model_version) {
    if (model_path.empty() || model_version == 0) return false;
    version_ = model_version;
    loaded_ = true;
    EDGE_LOG_INFO("SimInference loaded model version " << version_ << " from " << model_path);
    return true;
}

bool SimInference::infer(const std::vector<Tile>& tiles, std::vector<TileScores>& out) {
    if (!loaded_) return false;
    out.clear();
    out.reserve(tiles.size());

    for (const auto& tile : tiles) {
        if (tile.data.empty() || tile.width == 0 || tile.height == 0) return false;

        std::uint64_t sum = 0;
        for (const auto value : tile.data) sum += value;
        const auto mean = static_cast<int>(sum / tile.data.size());

        std::uint32_t bright = 0;
        std::uint32_t dark = 0;
        for (const auto value : tile.data) {
            const int delta = static_cast<int>(value) - mean;
            if (delta > 30) ++bright;
            else if (delta < -30) ++dark;
        }

        TileScores scores;
        scores.contamination = clamp01(static_cast<float>(bright) / 12.0f);
        scores.flaw = clamp01(static_cast<float>(dark) / 12.0f);
        scores.anomaly = clamp01(static_cast<float>(bright + dark) / 60.0f) * 0.3f;
        out.push_back(scores);
    }

    return true;
}

}  // namespace edge
