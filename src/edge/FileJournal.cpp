#include "FileJournal.hpp"

#include <fstream>
#include <iomanip>
#include <sstream>

namespace edge {
namespace {

std::string escapeJson(const std::string& input) {
    std::string output;
    output.reserve(input.size());
    for (const char c : input) {
        switch (c) {
            case '"': output += "\\\""; break;
            case '\\': output += "\\\\"; break;
            case '\n': output += " "; break;
            case '\r': output += " "; break;
            default: output += c; break;
        }
    }
    return output;
}

std::string defectDetailsJson(const std::vector<DefectDetail>& details) {
    std::ostringstream output;
    output << '[';
    for (std::size_t i = 0; i < details.size(); ++i) {
        if (i != 0) output << ',';
        const auto& detail = details[i];
        output << "{\"type\":\"" << escapeJson(detail.type) << '"'
               << ",\"score\":" << detail.score
               << ",\"threshold\":" << detail.threshold
               << ",\"tile_index\":" << detail.tile_index
               << ",\"tile_rect\":[" << detail.tile_rect.x << ',' << detail.tile_rect.y << ','
               << detail.tile_rect.width << ',' << detail.tile_rect.height << ']'
               << ",\"reason\":\"" << escapeJson(detail.reason) << "\"}";
    }
    output << ']';
    return output.str();
}

std::uint64_t fnv1a(const std::string& input) {
    std::uint64_t hash = 1469598103934665603ULL;
    for (const unsigned char c : input) {
        hash ^= c;
        hash *= 1099511628211ULL;
    }
    return hash;
}

}  // namespace

FileJournal::FileJournal(std::string path) : path_(std::move(path)) {}

bool FileJournal::open() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::ofstream probe(path_, std::ios::app);
    if (!probe) return false;
    open_ = true;
    return true;
}

void FileJournal::close() {
    std::lock_guard<std::mutex> lock(mutex_);
    open_ = false;
}

bool FileJournal::append(const UnitResult& result) {
    if (!open_) return false;
    std::lock_guard<std::mutex> lock(mutex_);

    const std::string details = defectDetailsJson(result.defect_details);
    std::ostringstream canonical;
    canonical << result.sequence << '|' << result.camera_id << '|'
              << toString(result.decision) << '|'
              << result.confidence << '|' << result.model_version << '|'
              << result.timestamp_ns << '|'
              << result.thresholds.contamination << ',' << result.thresholds.flaw << ','
              << result.thresholds.anomaly << '|'
              << result.reason << '|' << details << '|'
              << result.published_to_plc << '|' << result.shadow;

    std::ostringstream line;
    line << "{\"sequence\":" << result.sequence
         << ",\"camera\":\"" << escapeJson(result.camera_id) << "\""
         << ",\"decision\":\"" << toString(result.decision) << "\""
         << ",\"confidence\":" << result.confidence
         << ",\"model_version\":" << result.model_version
         << ",\"timestamp_ns\":" << result.timestamp_ns
         << ",\"thresholds\":{\"contamination\":" << result.thresholds.contamination
         << ",\"flaw\":" << result.thresholds.flaw
         << ",\"anomaly\":" << result.thresholds.anomaly << "}"
         << ",\"reason\":\"" << escapeJson(result.reason) << "\""
         << ",\"defects\":" << details
         << ",\"published_to_plc\":" << (result.published_to_plc ? "true" : "false")
         << ",\"shadow\":" << (result.shadow ? "true" : "false")
         << ",\"checksum\":\"" << std::hex << fnv1a(canonical.str()) << std::dec << "\"}";

    std::ofstream output(path_, std::ios::app);
    if (!output) return false;
    output << line.str() << '\n';
    return output.good();
}

}  // namespace edge
