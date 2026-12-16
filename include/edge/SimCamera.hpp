#pragma once

#include "Interfaces.hpp"

#include <cstdint>
#include <optional>
#include <string>

namespace edge {

class SimCamera final : public ICamera {
public:
    explicit SimCamera(std::uint32_t width, std::uint32_t height, double defect_rate);

    bool open() override;
    void close() override;
    std::optional<Image> grab(std::uint32_t timeout_ms) override;
    std::string name() const override { return "SimCamera"; }

private:
    std::uint32_t width_;
    std::uint32_t height_;
    double defect_rate_;
    SequenceId next_{1};
    bool open_{false};
};

}  // namespace edge
