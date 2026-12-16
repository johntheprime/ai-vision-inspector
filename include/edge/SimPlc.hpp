#pragma once

#include "Interfaces.hpp"

#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

namespace edge {

struct PlcWriteRecord {
    UnitResult result;
    TimestampNs received_ns{0};
    bool within_deadline{false};
};

class SimPlc final : public IPlc {
public:
    explicit SimPlc(std::uint32_t decision_timeout_ms);

    bool connect() override;
    void disconnect() override;
    PlcWriteResult write(const UnitResult& result, std::uint32_t timeout_ms) override;
    bool heartbeat() override;
    std::string name() const override { return "SimPlc"; }

    std::vector<PlcWriteRecord> writes() const;
    void setHealthy(bool healthy);
    std::uint32_t heartbeatCount() const;

private:
    std::uint32_t decision_timeout_ms_;
    bool connected_{false};
    bool healthy_{true};
    std::uint32_t heartbeat_count_{0};
    std::vector<PlcWriteRecord> writes_;
    mutable std::mutex mutex_;
};

}  // namespace edge
