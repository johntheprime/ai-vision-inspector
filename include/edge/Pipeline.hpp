#pragma once

#include "Aggregator.hpp"
#include "Interfaces.hpp"
#include "Preprocessor.hpp"
#include "Types.hpp"

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <thread>
#include <vector>

namespace edge {

// Prometheus histogram boundaries (seconds) for trigger-to-emit latency.
inline constexpr std::array<double, 8> kDecisionLatencyBucketsSeconds{
    0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0};

struct PipelineOptions {
    std::uint32_t decision_timeout_ms{500};
    std::uint32_t heartbeat_interval_ms{500};
    bool fail_closed{true};
    bool shadow_mode{false};
};

struct PipelineStats {
    std::uint64_t total{0};
    std::uint64_t pass{0};
    std::uint64_t fail{0};
    std::uint64_t unknown{0};
    std::uint64_t plc_errors{0};
    std::uint64_t camera_timeouts{0};
    std::uint64_t camera_qc_failures{0};
    std::uint64_t preprocessing_failures{0};
    std::uint64_t inference_failures{0};
    std::uint64_t deadline_misses{0};
    std::uint64_t journal_failures{0};
    std::uint64_t uplink_failures{0};
    std::uint64_t latency_count{0};
    double latency_sum_seconds{0.0};
    std::array<std::uint64_t, kDecisionLatencyBucketsSeconds.size()> latency_buckets{};
};

class Pipeline {
public:
    Pipeline(ICamera& camera,
             IInference& inference,
             IPlc& plc,
             IJournal& journal,
             IUplink& uplink,
             Preprocessor preprocessor,
             Aggregator aggregator,
             PipelineOptions options,
             std::size_t recent_limit = 200);

    ~Pipeline();

    bool initialize();
    void runUnits(std::uint32_t count);
    void runFor(std::uint32_t seconds);
    void runForever();
    void stop();

    std::vector<UnitResult> results() const;
    std::vector<UnitResult> recentResults(std::size_t limit) const;
    PipelineStats stats() const;
    std::uint32_t unknownCount() const;
    std::uint32_t modelVersion() const { return inference_.modelVersion(); }
    double unitsPerMinute() const;
    bool plcHealthy() const { return plc_healthy_.load(); }
    bool shadowMode() const { return options_.shadow_mode; }

    // Optional observer invoked after each decision is journaled and uplinked
    // (used by the HMI review queue and MES outbox). Must be set before run.
    using ResultSink = std::function<void(const UnitResult&)>;
    void setResultSink(ResultSink sink);

private:
    void processOne();
    void heartbeatLoop();
    UnitResult makeUnknown(const Image& image, const std::string& reason) const;
    void emit(const UnitResult& result);

    ICamera& camera_;
    IInference& inference_;
    IPlc& plc_;
    IJournal& journal_;
    IUplink& uplink_;
    Preprocessor preprocessor_;
    Aggregator aggregator_;
    PipelineOptions options_;
    std::size_t recent_limit_;

    mutable std::mutex results_mutex_;
    std::deque<UnitResult> recent_;
    std::deque<TimestampNs> emit_times_;
    PipelineStats stats_;
    ResultSink result_sink_;

    std::atomic<bool> stop_{false};
    std::atomic<bool> shutdown_{false};
    std::atomic<bool> plc_healthy_{true};
    std::thread heartbeat_thread_;
};

}  // namespace edge
