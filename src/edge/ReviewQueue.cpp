#include "ReviewQueue.hpp"

#include "Logger.hpp"
#include "Sha256.hpp"

#include <algorithm>
#include <cstdlib>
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

std::string unescapeJson(const std::string& input) {
    std::string output;
    output.reserve(input.size());
    for (std::size_t i = 0; i < input.size(); ++i) {
        if (input[i] != '\\' || i + 1 >= input.size()) {
            output += input[i];
            continue;
        }
        const char next = input[++i];
        switch (next) {
            case 'n': output += '\n'; break;
            case 'r': output += '\r'; break;
            case 't': output += '\t'; break;
            case '"': output += '"'; break;
            case '\\': output += '\\'; break;
            default: output += next; break;
        }
    }
    return output;
}

// Minimal field readers for our own emitted flat JSON lines.
bool readStringField(const std::string& line, const std::string& key, std::string& out) {
    const auto marker = "\"" + key + "\":\"";
    const auto start = line.find(marker);
    if (start == std::string::npos) return false;
    std::size_t pos = start + marker.size();
    std::string raw;
    while (pos < line.size()) {
        if (line[pos] == '\\' && pos + 1 < line.size()) {
            raw += line[pos];
            raw += line[pos + 1];
            pos += 2;
            continue;
        }
        if (line[pos] == '"') break;
        raw += line[pos++];
    }
    out = unescapeJson(raw);
    return true;
}

bool readNumberField(const std::string& line, const std::string& key, std::string& out) {
    const auto marker = "\"" + key + "\":";
    auto start = line.find(marker);
    if (start == std::string::npos) return false;
    start += marker.size();
    while (start < line.size() && (line[start] == ' ' || line[start] == '\t')) ++start;
    const auto end = line.find_first_of(",}", start);
    if (end == std::string::npos) return false;
    out = line.substr(start, end - start);
    return !out.empty();
}

bool readBoolField(const std::string& line, const std::string& key, bool& out) {
    const auto marker = "\"" + key + "\":";
    const auto start = line.find(marker);
    if (start == std::string::npos) return false;
    const auto pos = start + marker.size();
    if (line.compare(pos, 4, "true") == 0) { out = true; return true; }
    if (line.compare(pos, 5, "false") == 0) { out = false; return true; }
    return false;
}

Decision parseDecision(const std::string& value) {
    if (value == "PASS") return Decision::Pass;
    if (value == "FAIL") return Decision::Fail;
    return Decision::Unknown;
}

bool constantTimeEquals(const std::string& a, const std::string& b) {
    if (a.size() != b.size()) return false;
    unsigned char diff = 0;
    for (std::size_t i = 0; i < a.size(); ++i) {
        diff |= static_cast<unsigned char>(a[i] ^ b[i]);
    }
    return diff == 0;
}

}  // namespace

ReviewQueue::ReviewQueue(std::string path, std::string signing_key, std::size_t max_items)
    : path_(std::move(path)), signing_key_(std::move(signing_key)),
      max_items_(max_items == 0 ? 1 : max_items) {}

bool ReviewQueue::open() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (open_) return true;
    items_.clear();

    std::ifstream input(path_);
    std::string line;
    while (std::getline(input, line)) {
        if (line.empty()) continue;
        std::string event;
        if (!readStringField(line, "event", event)) continue;
        std::string seq_text;
        if (!readNumberField(line, "sequence", seq_text)) continue;
        SequenceId sequence = 0;
        try {
            sequence = static_cast<SequenceId>(std::stoul(seq_text));
        } catch (const std::exception&) {
            continue;
        }

        if (event == "queued") {
            ReviewItem item;
            item.sequence = sequence;
            readStringField(line, "camera", item.camera_id);
            std::string decision;
            readStringField(line, "decision", decision);
            item.model_decision = parseDecision(decision);
            std::string value;
            if (readNumberField(line, "confidence", value)) item.confidence = std::stof(value);
            if (readNumberField(line, "model_version", value)) {
                item.model_version = static_cast<std::uint32_t>(std::stoul(value));
            }
            if (readNumberField(line, "timestamp_ns", value)) {
                item.timestamp_ns = static_cast<TimestampNs>(std::stoull(value));
            }
            readStringField(line, "reason", item.reason);
            readBoolField(line, "shadow", item.shadow);
            const auto existing = std::find_if(items_.begin(), items_.end(),
                [sequence](const ReviewItem& candidate) { return candidate.sequence == sequence; });
            if (existing == items_.end()) items_.push_back(std::move(item));
        } else if (event == "reviewed") {
            auto existing = std::find_if(items_.begin(), items_.end(),
                [sequence](const ReviewItem& candidate) { return candidate.sequence == sequence; });
            if (existing == items_.end()) {
                ReviewItem item;
                item.sequence = sequence;
                items_.push_back(std::move(item));
                existing = items_.end() - 1;
            }
            existing->status = "reviewed";
            readStringField(line, "disposition", existing->disposition);
            readStringField(line, "operator", existing->operator_id);
            readStringField(line, "review_reason", existing->review_reason);
            readStringField(line, "meaning", existing->meaning);
            readStringField(line, "signature", existing->signature);
            std::string value;
            if (readNumberField(line, "reviewed_at_ns", value)) {
                existing->reviewed_at_ns = static_cast<TimestampNs>(std::stoull(value));
            }
        }
    }

    std::ofstream probe(path_, std::ios::app);
    if (!probe) {
        EDGE_LOG_ERROR("cannot open review queue at " << path_);
        return false;
    }
    open_ = true;
    return true;
}

void ReviewQueue::close() {
    std::lock_guard<std::mutex> lock(mutex_);
    open_ = false;
}

void ReviewQueue::appendEventLocked(const std::string& line) {
    std::ofstream output(path_, std::ios::app);
    if (!output) {
        EDGE_LOG_ERROR("review queue append failed: " << path_);
        return;
    }
    output << line << '\n';
}

void ReviewQueue::observe(const UnitResult& result) {
    if (!(result.shadow || result.decision == Decision::Unknown)) return;
    std::lock_guard<std::mutex> lock(mutex_);
    if (!open_) return;

    for (const auto& existing : items_) {
        if (existing.sequence == result.sequence) return;
    }

    ReviewItem item;
    item.sequence = result.sequence;
    item.camera_id = result.camera_id;
    item.model_decision = result.decision;
    item.confidence = result.confidence;
    item.model_version = result.model_version;
    item.timestamp_ns = result.timestamp_ns;
    item.reason = result.reason;
    item.shadow = result.shadow;
    item.defects = result.defect_details;

    items_.push_back(item);
    while (items_.size() > max_items_) items_.erase(items_.begin());

    std::ostringstream line;
    line << "{\"event\":\"queued\""
         << ",\"sequence\":" << item.sequence
         << ",\"camera\":\"" << escapeJson(item.camera_id) << "\""
         << ",\"decision\":\"" << toString(item.model_decision) << "\""
         << ",\"confidence\":" << item.confidence
         << ",\"model_version\":" << item.model_version
         << ",\"timestamp_ns\":" << item.timestamp_ns
         << ",\"reason\":\"" << escapeJson(item.reason) << "\""
         << ",\"shadow\":" << (item.shadow ? "true" : "false")
         << '}';
    appendEventLocked(line.str());
}

std::string ReviewQueue::signingPayload(const ReviewItem& item,
                                        const std::string& disposition,
                                        const std::string& operator_id,
                                        const std::string& reason,
                                        const std::string& meaning,
                                        TimestampNs reviewed_at_ns) {
    std::ostringstream payload;
    payload << item.sequence << '|' << disposition << '|' << operator_id << '|'
            << reason << '|' << meaning << '|' << reviewed_at_ns;
    return payload.str();
}

bool ReviewQueue::disposition(SequenceId sequence, const ReviewRequest& request,
                              std::string& error, ReviewItem* updated) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!open_) {
        error = "review queue is not open";
        return false;
    }
    if (request.disposition != "PASS" && request.disposition != "FAIL") {
        error = "disposition must be PASS or FAIL";
        return false;
    }
    if (request.operator_id.empty()) {
        error = "operator is required";
        return false;
    }
    if (request.reason.empty()) {
        error = "reason is required";
        return false;
    }

    auto it = std::find_if(items_.begin(), items_.end(),
        [sequence](const ReviewItem& candidate) { return candidate.sequence == sequence; });
    if (it == items_.end()) {
        error = "review item not found";
        return false;
    }
    if (it->status == "reviewed") {
        error = "unit already reviewed; dispositions are immutable";
        return false;
    }

    it->disposition = request.disposition;
    it->operator_id = request.operator_id;
    it->review_reason = request.reason;
    it->meaning = request.meaning.empty() ? "human disposition" : request.meaning;
    it->reviewed_at_ns = nowNs();
    it->signature = hmacSha256Hex(signing_key_,
        signingPayload(*it, it->disposition, it->operator_id, it->review_reason,
                       it->meaning, it->reviewed_at_ns));
    it->status = "reviewed";

    std::ostringstream line;
    line << "{\"event\":\"reviewed\""
         << ",\"sequence\":" << it->sequence
         << ",\"disposition\":\"" << escapeJson(it->disposition) << "\""
         << ",\"operator\":\"" << escapeJson(it->operator_id) << "\""
         << ",\"review_reason\":\"" << escapeJson(it->review_reason) << "\""
         << ",\"meaning\":\"" << escapeJson(it->meaning) << "\""
         << ",\"signature\":\"" << it->signature << "\""
         << ",\"reviewed_at_ns\":" << it->reviewed_at_ns
         << '}';
    appendEventLocked(line.str());

    if (updated) *updated = *it;
    return true;
}

bool ReviewQueue::verify(const ReviewItem& item) const {
    if (item.signature.empty() || item.status != "reviewed") return false;
    const auto expected = hmacSha256Hex(signing_key_,
        signingPayload(item, item.disposition, item.operator_id, item.review_reason,
                       item.meaning, item.reviewed_at_ns));
    return constantTimeEquals(expected, item.signature);
}

std::vector<ReviewItem> ReviewQueue::pending() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<ReviewItem> output;
    for (const auto& item : items_) {
        if (item.status == "pending") output.push_back(item);
    }
    return output;
}

std::vector<ReviewItem> ReviewQueue::all() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return items_;
}

std::optional<ReviewItem> ReviewQueue::find(SequenceId sequence) const {
    std::lock_guard<std::mutex> lock(mutex_);
    for (const auto& item : items_) {
        if (item.sequence == sequence) return item;
    }
    return std::nullopt;
}

std::size_t ReviewQueue::pendingCount() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::size_t count = 0;
    for (const auto& item : items_) {
        if (item.status == "pending") ++count;
    }
    return count;
}

std::size_t ReviewQueue::reviewedCount() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::size_t count = 0;
    for (const auto& item : items_) {
        if (item.status == "reviewed") ++count;
    }
    return count;
}

}  // namespace edge
