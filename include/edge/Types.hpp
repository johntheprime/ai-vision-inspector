#pragma once

#include <chrono>
#include <cstdint>
#include <string>
#include <vector>

namespace edge {

using SequenceId = std::uint32_t;
using TimestampNs = std::uint64_t;

enum class Decision : std::uint16_t {
    Pass = 0,
    Fail = 1,
    Unknown = 2
};

const char* toString(Decision decision);

struct Rect {
    std::uint32_t x{0};
    std::uint32_t y{0};
    std::uint32_t width{0};
    std::uint32_t height{0};
};

struct Image {
    SequenceId sequence{0};
    std::string camera_id{"unknown"};
    TimestampNs timestamp_ns{0};
    std::uint32_t width{0};
    std::uint32_t height{0};
    std::uint32_t channels{1};
    std::vector<std::uint8_t> data;
    bool quality_ok{true};
    std::string quality_note;
};

struct Tile {
    SequenceId sequence{0};
    std::uint32_t index{0};
    Rect rect;
    std::uint32_t width{0};
    std::uint32_t height{0};
    std::vector<std::uint8_t> data;
};

struct TileScores {
    float contamination{0.0f};
    float flaw{0.0f};
    float anomaly{0.0f};
};

struct Thresholds {
    float contamination{0.55f};
    float flaw{0.55f};
    float anomaly{0.65f};
};

struct DefectDetail {
    std::string type;
    float score{0.0f};
    float threshold{0.0f};
    std::uint32_t tile_index{0};
    Rect tile_rect;
    std::string reason;
};

struct UnitResult {
    SequenceId sequence{0};
    std::string camera_id{"unknown"};
    Decision decision{Decision::Unknown};
    float confidence{0.0f};
    std::uint32_t model_version{0};
    TimestampNs timestamp_ns{0};
    Thresholds thresholds;
    std::vector<std::uint32_t> top_tiles;
    std::vector<TileScores> tile_scores;
    std::vector<DefectDetail> defect_details;
    std::string reason;
    bool published_to_plc{false};
    // Shadow mode: the unit was decided and recorded for human disposition,
    // but no reject decision was sent to the PLC.
    bool shadow{false};
};

inline float clamp01(float value) {
    if (value < 0.0f) return 0.0f;
    if (value > 1.0f) return 1.0f;
    return value;
}

inline TimestampNs nowNs() {
    return static_cast<TimestampNs>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::system_clock::now().time_since_epoch())
            .count());
}

}  // namespace edge
