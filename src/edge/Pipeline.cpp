#include "Pipeline.hpp"

#include "Logger.hpp"

#include <algorithm>
#include <chrono>
#include <thread>

namespace edge {

Pipeline::Pipeline(ICamera& camera,
                   IInference& inference,
                   IPlc& plc,
                   IJournal& journal,
                   IUplink& uplink,
                   Preprocessor preprocessor,
                   Aggregator aggregator,
                   PipelineOptions options,
                   std::size_t recent_limit)
    : camera_(camera),
      inference_(inference),
      plc_(plc),
      journal_(journal),
      uplink_(uplink),
      preprocessor_(std::move(preprocessor)),
      aggregator_(std::move(aggregator)),
      options_(options),
      recent_limit_(recent_limit == 0 ? 1 : recent_limit) {}

Pipeline::~Pipeline() {
    stop();
}

bool Pipeline::initialize() {
    if (!camera_.open()) {
        EDGE_LOG_ERROR("camera open failed");
        return false;
    }
    if (!plc_.connect()) {
        EDGE_LOG_ERROR("PLC connect failed");
        return false;
    }
    if (!journal_.open()) {
        EDGE_LOG_ERROR("journal open failed");
        return false;
    }
    if (inference_.modelVersion() == 0) {
        EDGE_LOG_ERROR("inference model not loaded");
        return false;
    }

    heartbeat_thread_ = std::thread(&Pipeline::heartbeatLoop, this);
    EDGE_LOG_INFO("pipeline initialized with model version " << inference_.modelVersion());
    return true;
}

void Pipeline::heartbeatLoop() {
    const auto interval = std::chrono::milliseconds(
        options_.heartbeat_interval_ms == 0 ? 500 : options_.heartbeat_interval_ms);

    while (!stop_.load()) {
        std::this_thread::sleep_for(interval);
        if (stop_.load()) break;
        const bool healthy = plc_.heartbeat();
        const bool previous = plc_healthy_.exchange(healthy);
        if (previous != healthy) {
            EDGE_LOG_WARNING("PLC health changed to " << (healthy ? "healthy" : "FAULTED"));
        }
    }
}

UnitResult Pipeline::makeUnknown(const Image& image, const std::string& reason) const {
    UnitResult result;
    result.sequence = image.sequence;
    result.camera_id = image.camera_id;
    result.timestamp_ns = image.timestamp_ns;
    DefectDetail detail;
    detail.type = "system";
    detail.reason = reason;
    result.defect_details.push_back(detail);
    result.model_version = inference_.modelVersion();
    result.decision = Decision::Unknown;
    result.reason = reason;
    result.shadow = options_.shadow_mode;
    return result;
}

void Pipeline::emit(const UnitResult& result) {
    const bool journal_ok = journal_.append(result);
    if (!journal_ok) {
        EDGE_LOG_ERROR("journal append failed for unit " << result.sequence);
    }
    const bool uplink_ok = uplink_.publish(result);
    if (!uplink_ok) {
        EDGE_LOG_WARNING("uplink publish failed for unit " << result.sequence);
    }

    const auto emitted_at = nowNs();
    const bool has_latency = result.timestamp_ns != 0 && emitted_at >= result.timestamp_ns;
    const double latency_seconds = has_latency
        ? static_cast<double>(emitted_at - result.timestamp_ns) / 1e9
        : 0.0;

    ResultSink sink;
    {
        std::lock_guard<std::mutex> lock(results_mutex_);
        if (!journal_ok) ++stats_.journal_failures;
        if (!uplink_ok) ++stats_.uplink_failures;
        if (has_latency) {
            ++stats_.latency_count;
            stats_.latency_sum_seconds += latency_seconds;
            for (std::size_t i = 0; i < kDecisionLatencyBucketsSeconds.size(); ++i) {
                if (latency_seconds <= kDecisionLatencyBucketsSeconds[i]) {
                    ++stats_.latency_buckets[i];
                }
            }
        }
        constexpr TimestampNs kWindowNs = 60ULL * 1000000000ULL;
        const auto cutoff = emitted_at > kWindowNs ? emitted_at - kWindowNs : 0;
        while (!emit_times_.empty() && emit_times_.front() < cutoff) emit_times_.pop_front();
        emit_times_.push_back(emitted_at);

        ++stats_.total;
        if (result.decision == Decision::Pass) ++stats_.pass;
        if (result.decision == Decision::Fail) ++stats_.fail;
        if (result.decision == Decision::Unknown) ++stats_.unknown;
        recent_.push_back(result);
        while (recent_.size() > recent_limit_) recent_.pop_front();
        sink = result_sink_;
    }
    if (sink) sink(result);

    EDGE_LOG_INFO("unit=" << result.sequence
                  << " decision=" << toString(result.decision)
                  << " confidence=" << result.confidence
                  << " reason=" << result.reason);
}

void Pipeline::setResultSink(ResultSink sink) {
    std::lock_guard<std::mutex> lock(results_mutex_);
    result_sink_ = std::move(sink);
}

void Pipeline::processOne() {
    const auto image = camera_.grab(1000);
    if (!image) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.camera_timeouts;
        }
        emit(makeUnknown(Image{}, "camera timeout"));
        return;
    }

    if (!image->quality_ok) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.camera_qc_failures;
        }
        emit(makeUnknown(*image, "failed image quality check: " + image->quality_note));
        return;
    }

    const auto tiles = preprocessor_.tile(*image);
    if (tiles.empty()) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.preprocessing_failures;
        }
        emit(makeUnknown(*image, "no tiles generated"));
        return;
    }

    std::vector<TileScores> scores;
    if (!inference_.infer(tiles, scores) || scores.size() != tiles.size()) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.inference_failures;
        }
        emit(makeUnknown(*image, "inference failed"));
        return;
    }

    UnitResult result = aggregator_.decide(*image, tiles, scores);

    const auto elapsed_ns = nowNs() - image->timestamp_ns;
    const auto deadline_ns = static_cast<std::uint64_t>(options_.decision_timeout_ms) * 1000000ULL;
    if (options_.fail_closed && elapsed_ns > deadline_ns) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.deadline_misses;
        }
        result = makeUnknown(*image, "decision deadline exceeded; fail-closed");
    }

    if (options_.shadow_mode) {
        // Shadow mode: decide and journal for human disposition, but never
        // command the PLC reject. Vision faults above still become UNKNOWN.
        result.shadow = true;
        result.published_to_plc = false;
        emit(result);
        return;
    }

    if (options_.fail_closed && !plc_healthy_.load()) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.plc_errors;
        }
        result = makeUnknown(*image, "PLC heartbeat lost; fail-closed");
    }

    auto plc_result = plc_.write(result, options_.decision_timeout_ms);
    if (!plc_result.accepted || !plc_result.acknowledged) {
        {
            std::lock_guard<std::mutex> lock(results_mutex_);
            ++stats_.plc_errors;
        }
        if (options_.fail_closed) {
            EDGE_LOG_ERROR("PLC rejected or failed to acknowledge unit "
                           << result.sequence << ": " << plc_result.note);
            result = makeUnknown(*image, "PLC write rejected or unacknowledged; fail-closed");
            plc_result = plc_.write(result, options_.decision_timeout_ms);
            if (!plc_result.accepted || !plc_result.acknowledged) {
                std::lock_guard<std::mutex> lock(results_mutex_);
                ++stats_.plc_errors;
            }
        }
    }
    result.published_to_plc = plc_result.accepted && plc_result.acknowledged;
    emit(result);
}

void Pipeline::runUnits(std::uint32_t count) {
    for (std::uint32_t i = 0; i < count && !stop_.load(); ++i) {
        processOne();
    }
}

void Pipeline::runFor(std::uint32_t seconds) {
    const auto start = std::chrono::steady_clock::now();
    while (!stop_.load()) {
        const auto elapsed = std::chrono::duration_cast<std::chrono::seconds>(
            std::chrono::steady_clock::now() - start).count();
        if (elapsed >= static_cast<std::int64_t>(seconds)) break;
        processOne();
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
}

void Pipeline::runForever() {
    while (!stop_.load()) processOne();
}

std::vector<UnitResult> Pipeline::results() const {
    std::lock_guard<std::mutex> lock(results_mutex_);
    return std::vector<UnitResult>(recent_.begin(), recent_.end());
}

std::vector<UnitResult> Pipeline::recentResults(std::size_t limit) const {
    std::lock_guard<std::mutex> lock(results_mutex_);
    std::vector<UnitResult> output;
    output.reserve(std::min(limit, recent_.size()));
    for (auto it = recent_.rbegin(); it != recent_.rend() && output.size() < limit; ++it) {
        output.push_back(*it);
    }
    return output;
}

PipelineStats Pipeline::stats() const {
    std::lock_guard<std::mutex> lock(results_mutex_);
    return stats_;
}

std::uint32_t Pipeline::unknownCount() const {
    std::lock_guard<std::mutex> lock(results_mutex_);
    return static_cast<std::uint32_t>(stats_.unknown);
}

double Pipeline::unitsPerMinute() const {
    std::lock_guard<std::mutex> lock(results_mutex_);
    const auto now = nowNs();
    constexpr TimestampNs kWindowNs = 60ULL * 1000000000ULL;
    const auto cutoff = now > kWindowNs ? now - kWindowNs : 0;
    std::uint64_t count = 0;
    for (auto it = emit_times_.rbegin(); it != emit_times_.rend() && *it >= cutoff; ++it) {
        ++count;
    }
    return static_cast<double>(count);
}

void Pipeline::stop() {
    stop_.store(true);
    if (heartbeat_thread_.joinable()) heartbeat_thread_.join();
    if (shutdown_.exchange(true)) return;
    camera_.close();
    plc_.disconnect();
    journal_.close();
}

}  // namespace edge
