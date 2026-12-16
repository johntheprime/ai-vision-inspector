#pragma once

#include "Interfaces.hpp"

#include <cstdint>
#include <string>

namespace edge {

class SimInference final : public IInference {
public:
    explicit SimInference(std::uint32_t initial_version = 1);

    bool load(const std::string& model_path, std::uint32_t model_version) override;
    bool infer(const std::vector<Tile>& tiles, std::vector<TileScores>& out) override;
    std::uint32_t modelVersion() const override { return version_; }
    std::string name() const override { return "SimInference"; }

private:
    std::uint32_t version_{0};
    bool loaded_{false};
};

}  // namespace edge
