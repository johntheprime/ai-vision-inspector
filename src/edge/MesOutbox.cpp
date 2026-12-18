#include "MesOutbox.hpp"

#include "Logger.hpp"

#include <fstream>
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
            case '\n': output += "\\n"; break;
            case '\r': output += "\\r"; break;
            case '\t': output += "\\t"; break;
            default: output += c; break;
        }
    }
    return output;
}

void appendDefects(std::ostringstream& output, const std::vector<DefectDetail>& details) {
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
}

}  // namespace

MesOutbox::MesOutbox(std::string path, std::string line_id)
    : path_(std::move(path)), line_id_(std::move(line_id)) {}

bool MesOutbox::open() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::ofstream probe(path_, std::ios::app);
    if (!probe) {
        EDGE_LOG_ERROR("cannot open MES outbox at " << path_);
        return false;
    }
    open_ = true;
    return true;
}

void MesOutbox::close() {
    std::lock_guard<std::mutex> lock(mutex_);
    open_ = false;
}

void MesOutbox::appendLineLocked(const std::string& line) {
    std::ofstream output(path_, std::ios::app);
    if (!output) {
        EDGE_LOG_ERROR("MES outbox append failed: " << path_);
        return;
    }
    output << line << '\n';
}

void MesOutbox::append(const UnitResult& result) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!open_) return;

    std::ostringstream line;
    line << "{\"record_type\":\"inspection\""
         << ",\"schema\":\"ebr.inspection.v1\""
         << ",\"line_id\":\"" << escapeJson(line_id_) << "\""
         << ",\"sequence\":" << result.sequence
         << ",\"camera\":\"" << escapeJson(result.camera_id) << "\""
         << ",\"decision\":\"" << toString(result.decision) << "\""
         << ",\"confidence\":" << result.confidence
         << ",\"model_version\":" << result.model_version
         << ",\"timestamp_ns\":" << result.timestamp_ns
         << ",\"thresholds\":{\"contamination\":" << result.thresholds.contamination
         << ",\"flaw\":" << result.thresholds.flaw
         << ",\"anomaly\":" << result.thresholds.anomaly << "}"
         << ",\"reason\":\"" << escapeJson(result.reason) << "\""
         << ",\"defects\":";
    appendDefects(line, result.defect_details);
    line << ",\"published_to_plc\":" << (result.published_to_plc ? "true" : "false")
         << ",\"shadow\":" << (result.shadow ? "true" : "false")
         << '}';
    appendLineLocked(line.str());
}

void MesOutbox::appendReview(const ReviewItem& item) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!open_) return;

    std::ostringstream line;
    line << "{\"record_type\":\"review\""
         << ",\"schema\":\"ebr.inspection.v1\""
         << ",\"line_id\":\"" << escapeJson(line_id_) << "\""
         << ",\"sequence\":" << item.sequence
         << ",\"model_decision\":\"" << toString(item.model_decision) << "\""
         << ",\"disposition\":\"" << escapeJson(item.disposition) << "\""
         << ",\"operator\":\"" << escapeJson(item.operator_id) << "\""
         << ",\"review_reason\":\"" << escapeJson(item.review_reason) << "\""
         << ",\"meaning\":\"" << escapeJson(item.meaning) << "\""
         << ",\"signature\":\"" << escapeJson(item.signature) << "\""
         << ",\"reviewed_at_ns\":" << item.reviewed_at_ns
         << '}';
    appendLineLocked(line.str());
}

MesOutbox::Page MesOutbox::readFrom(std::size_t since, std::size_t limit) const {
    std::lock_guard<std::mutex> lock(mutex_);
    Page page;
    std::ifstream input(path_);
    std::string line;
    std::size_t index = 0;
    while (std::getline(input, line)) {
        if (line.empty()) continue;
        if (index >= since && page.records.size() < limit) page.records.push_back(line);
        ++index;
    }
    page.total = index;
    return page;
}

std::size_t MesOutbox::count() const {
    return readFrom(0, 0).total;
}

}  // namespace edge
