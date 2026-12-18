#include "Config.hpp"

#include "Logger.hpp"

#include <algorithm>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <string>

namespace edge {
namespace {

std::string trim(const std::string& value) {
    const auto first = value.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    const auto last = value.find_last_not_of(" \t\r\n");
    return value.substr(first, last - first + 1);
}

bool parseUInt(const std::string& value, std::uint32_t& out, std::string& error, const std::string& key) {
    try {
        std::size_t consumed = 0;
        const auto parsed = std::stoull(value, &consumed);
        if (consumed != value.size() || parsed > UINT32_MAX) {
            error = "invalid unsigned integer for " + key + ": " + value;
            return false;
        }
        out = static_cast<std::uint32_t>(parsed);
        return true;
    } catch (const std::exception&) {
        error = "invalid unsigned integer for " + key + ": " + value;
        return false;
    }
}

bool parseFloat(const std::string& value, float& out, std::string& error, const std::string& key) {
    try {
        std::size_t consumed = 0;
        out = std::stof(value, &consumed);
        if (consumed != value.size()) {
            error = "invalid number for " + key + ": " + value;
            return false;
        }
        return true;
    } catch (const std::exception&) {
        error = "invalid number for " + key + ": " + value;
        return false;
    }
}

bool parseDouble(const std::string& value, double& out, std::string& error, const std::string& key) {
    try {
        std::size_t consumed = 0;
        out = std::stod(value, &consumed);
        if (consumed != value.size()) {
            error = "invalid number for " + key + ": " + value;
            return false;
        }
        return true;
    } catch (const std::exception&) {
        error = "invalid number for " + key + ": " + value;
        return false;
    }
}

bool parseBool(const std::string& value, bool& out, std::string& error, const std::string& key) {
    const auto lowered = trim(value);
    if (lowered == "true" || lowered == "1" || lowered == "yes" || lowered == "on") {
        out = true;
        return true;
    }
    if (lowered == "false" || lowered == "0" || lowered == "no" || lowered == "off") {
        out = false;
        return true;
    }
    error = "invalid boolean for " + key + ": " + value;
    return false;
}

}  // namespace

EdgeConfig EdgeConfig::defaults() {
    return EdgeConfig{};
}

bool EdgeConfig::loadFile(const std::string& path, std::string& error) {
    std::ifstream input(path);
    if (!input) {
        error = "cannot open config file: " + path;
        return false;
    }

    std::string section;
    std::string line;
    std::size_t line_number = 0;

    while (std::getline(input, line)) {
        ++line_number;
        const auto stripped = trim(line);
        if (stripped.empty() || stripped[0] == '#' || stripped[0] == ';') continue;

        if (stripped.front() == '[' && stripped.back() == ']') {
            section = trim(stripped.substr(1, stripped.size() - 2));
            continue;
        }

        const auto equals = stripped.find('=');
        if (equals == std::string::npos) {
            error = path + ":" + std::to_string(line_number) + ": expected key=value";
            return false;
        }

        const auto key = trim(stripped.substr(0, equals));
        const auto value = trim(stripped.substr(equals + 1));
        const auto qualified = section.empty() ? key : section + "." + key;

        if (qualified == "camera.backend") camera.backend = value;
        else if (qualified == "camera.width") { if (!parseUInt(value, camera.width, error, qualified)) return false; }
        else if (qualified == "camera.height") { if (!parseUInt(value, camera.height, error, qualified)) return false; }
        else if (qualified == "camera.defect_rate") { if (!parseDouble(value, camera.defect_rate, error, qualified)) return false; }
        else if (qualified == "camera.device_index") { if (!parseUInt(value, camera.device_index, error, qualified)) return false; }
        else if (qualified == "camera.trigger_mode") camera.trigger_mode = value;
        else if (qualified == "camera.trigger_source") camera.trigger_source = value;
        else if (qualified == "camera.exposure_us") { if (!parseUInt(value, camera.exposure_us, error, qualified)) return false; }
        else if (qualified == "camera.frame_timeout_ms") { if (!parseUInt(value, camera.frame_timeout_ms, error, qualified)) return false; }
        else if (qualified == "inference.backend") inference.backend = value;
        else if (qualified == "inference.model_path") inference.model_path = value;
        else if (qualified == "inference.model_version") { if (!parseUInt(value, inference.model_version, error, qualified)) return false; }
        else if (qualified == "inference.input_name") inference.input_name = value;
        else if (qualified == "inference.gpu_memory_mb") { if (!parseUInt(value, inference.gpu_memory_mb, error, qualified)) return false; }
        else if (qualified == "inference.tensorrt_workspace_mb") { if (!parseUInt(value, inference.tensorrt_workspace_mb, error, qualified)) return false; }
        else if (qualified == "inference.batch_size") { if (!parseUInt(value, inference.batch_size, error, qualified)) return false; }
        else if (qualified == "inference.use_tensorrt") { if (!parseBool(value, inference.use_tensorrt, error, qualified)) return false; }
        else if (qualified == "plc.backend") plc.backend = value;
        else if (qualified == "plc.host") plc.host = value;
        else if (qualified == "plc.port") { std::uint32_t port = 0; if (!parseUInt(value, port, error, qualified)) return false; plc.port = static_cast<std::uint16_t>(port); }
        else if (qualified == "plc.unit_id") { std::uint32_t unit = 0; if (!parseUInt(value, unit, error, qualified)) return false; plc.unit_id = static_cast<std::uint16_t>(unit); }
        else if (qualified == "plc.register_base") { std::uint32_t base = 0; if (!parseUInt(value, base, error, qualified)) return false; plc.register_base = static_cast<std::uint16_t>(base); }
        else if (qualified == "plc.decision_timeout_ms") { if (!parseUInt(value, plc.decision_timeout_ms, error, qualified)) return false; }
        else if (qualified == "plc.response_timeout_ms") { if (!parseUInt(value, plc.response_timeout_ms, error, qualified)) return false; }
        else if (qualified == "plc.retries") { if (!parseUInt(value, plc.retries, error, qualified)) return false; }
        else if (qualified == "plc.heartbeat_interval_ms") { if (!parseUInt(value, plc.heartbeat_interval_ms, error, qualified)) return false; }
        else if (qualified == "plc.stale_timeout_ms") { if (!parseUInt(value, plc.stale_timeout_ms, error, qualified)) return false; }
        else if (qualified == "preprocess.tile_size") { if (!parseUInt(value, preprocess.tile_size, error, qualified)) return false; }
        else if (qualified == "preprocess.stride") { if (!parseUInt(value, preprocess.stride, error, qualified)) return false; }
        else if (qualified == "decision.threshold_contamination") { if (!parseFloat(value, decision.thresholds.contamination, error, qualified)) return false; }
        else if (qualified == "decision.threshold_flaw") { if (!parseFloat(value, decision.thresholds.flaw, error, qualified)) return false; }
        else if (qualified == "decision.threshold_anomaly") { if (!parseFloat(value, decision.thresholds.anomaly, error, qualified)) return false; }
        else if (qualified == "decision.top_k") { if (!parseUInt(value, decision.top_k, error, qualified)) return false; }
        else if (qualified == "decision.fail_closed") { if (!parseBool(value, decision.fail_closed, error, qualified)) return false; }
        else if (qualified == "decision.shadow_mode") { if (!parseBool(value, decision.shadow_mode, error, qualified)) return false; }
        else if (qualified == "runtime.max_pending") { if (!parseUInt(value, runtime.max_pending, error, qualified)) return false; }
        else if (qualified == "runtime.run_seconds") { if (!parseUInt(value, runtime.run_seconds, error, qualified)) return false; }
        else if (qualified == "runtime.journal_path") runtime.journal_path = value;
        else if (qualified == "database.backend") database.backend = value;
        else if (qualified == "database.conninfo") database.conninfo = value;
        else if (qualified == "server.host") server.host = value;
        else if (qualified == "server.port") { std::uint32_t port = 0; if (!parseUInt(value, port, error, qualified)) return false; server.port = static_cast<std::uint16_t>(port); }
        else if (qualified == "server.static_root") server.static_root = value;
        else if (qualified == "server.recent_limit") { std::uint32_t limit = 0; if (!parseUInt(value, limit, error, qualified)) return false; server.recent_limit = limit; }
        else if (qualified == "review.enabled") { if (!parseBool(value, review.enabled, error, qualified)) return false; }
        else if (qualified == "review.path") review.path = value;
        else if (qualified == "review.signing_key") review.signing_key = value;
        else if (qualified == "mes.enabled") { if (!parseBool(value, mes.enabled, error, qualified)) return false; }
        else if (qualified == "mes.path") mes.path = value;
        else if (qualified == "mes.line_id") mes.line_id = value;
        else EDGE_LOG_WARNING("unknown config key ignored: " << qualified);
    }

    if (preprocess.tile_size == 0 || preprocess.stride == 0) {
        error = "preprocess.tile_size and preprocess.stride must be greater than zero";
        return false;
    }
    if (camera.width < preprocess.tile_size || camera.height < preprocess.tile_size) {
        error = "camera resolution is smaller than the tile size";
        return false;
    }

    return true;
}

}  // namespace edge
