#include "SimCamera.hpp"
#include "Logger.hpp"

#include <chrono>
#include <thread>

namespace edge {

SimCamera::SimCamera(std::uint32_t width, std::uint32_t height, double defect_rate)
    : width_(width), height_(height), defect_rate_(defect_rate) {}

bool SimCamera::open() {
    open_ = true;
    EDGE_LOG_INFO("SimCamera opened " << width_ << "x" << height_ << " defect_rate=" << defect_rate_);
    return true;
}

void SimCamera::close() {
    open_ = false;
}

std::optional<Image> SimCamera::grab(std::uint32_t timeout_ms) {
    (void)timeout_ms;
    if (!open_) return std::nullopt;

    std::this_thread::sleep_for(std::chrono::milliseconds(2));

    Image image;
    image.sequence = next_++;
    image.camera_id = "SIM-CAM-01";
    image.width = width_;
    image.height = height_;
    image.channels = 1;
    image.timestamp_ns = nowNs();
    image.data.resize(static_cast<std::size_t>(width_) * height_);

    std::uint32_t state = image.sequence * 2654435761u + 17u;
    auto noise = [&state]() {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state;
    };

    for (auto& pixel : image.data) {
        pixel = static_cast<std::uint8_t>(100 + static_cast<int>(noise() % 5) - 2);
    }

    const auto phase = static_cast<double>(image.sequence % 100) / 100.0;
    if (phase < defect_rate_) {
        const bool contamination = (image.sequence % 2) == 0;
        if (contamination) {
            const std::uint32_t left = width_ / 3;
            const std::uint32_t top = height_ / 2;
            for (std::uint32_t y = top; y < top + 8 && y < height_; ++y) {
                for (std::uint32_t x = left; x < left + 8 && x < width_; ++x) {
                    image.data[static_cast<std::size_t>(y) * width_ + x] = 210;
                }
            }
            image.quality_note = "injected contamination";
        } else {
            const std::uint32_t top = height_ / 2;
            for (std::uint32_t y = top; y < top + 3 && y < height_; ++y) {
                for (std::uint32_t x = width_ / 5; x < width_ / 2 && x < width_; ++x) {
                    image.data[static_cast<std::size_t>(y) * width_ + x] = 25;
                }
            }
            image.quality_note = "injected surface flaw";
        }
    }

    return image;
}

}  // namespace edge
