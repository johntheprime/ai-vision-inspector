#pragma once

#include "Types.hpp"

#include <cstdint>
#include <vector>

namespace edge {

class Aggregator {
public:
    Aggregator(Thresholds thresholds, std::uint32_t top_k, std::uint32_t model_version);

    UnitResult decide(const Image& image, const std::vector<Tile>& tiles,
                      const std::vector<TileScores>& scores) const;

    const Thresholds& thresholds() const { return thresholds_; }

private:
    Thresholds thresholds_;
    std::uint32_t top_k_;
    std::uint32_t model_version_;
};

}  // namespace edge
