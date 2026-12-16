#include "SimPlc.hpp"
#include "Logger.hpp"

namespace edge {

SimPlc::SimPlc(std::uint32_t decision_timeout_ms) : decision_timeout_ms_(decision_timeout_ms) {}

bool SimPlc::connect() {
    std::lock_guard<std::mutex> lock(mutex_);
    connected_ = true;
    EDGE_LOG_INFO("SimPlc connected");
    return true;
}

void SimPlc::disconnect() {
    std::lock_guard<std::mutex> lock(mutex_);
    connected_ = false;
}

PlcWriteResult SimPlc::write(const UnitResult& result, std::uint32_t timeout_ms) {
    std::lock_guard<std::mutex> lock(mutex_);
    PlcWriteResult write_result;
    if (!connected_) {
        write_result.note = "not connected";
        return write_result;
    }

    const auto received = nowNs();
    const auto limit = std::uint64_t(timeout_ms == 0 ? decision_timeout_ms_ : timeout_ms) * 1000000ULL;
    const bool within_deadline = received >= result.timestamp_ns &&
                                 received - result.timestamp_ns <= limit;

    writes_.push_back(PlcWriteRecord{result, received, within_deadline});
    write_result.accepted = true;
    write_result.acknowledged = true;
    write_result.note = within_deadline ? "accepted within deadline" : "accepted late";
    return write_result;
}

bool SimPlc::heartbeat() {
    std::lock_guard<std::mutex> lock(mutex_);
    ++heartbeat_count_;
    return connected_ && healthy_;
}

std::vector<PlcWriteRecord> SimPlc::writes() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return writes_;
}

void SimPlc::setHealthy(bool healthy) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (healthy_ != healthy) {
        EDGE_LOG_WARNING("SimPlc health set to " << (healthy ? "healthy" : "faulted"));
    }
    healthy_ = healthy;
}

std::uint32_t SimPlc::heartbeatCount() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return heartbeat_count_;
}

}  // namespace edge
