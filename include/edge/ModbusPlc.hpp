#pragma once

#include "Interfaces.hpp"

#include <array>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>

namespace edge {

struct ModbusPlcConfig {
    std::string host{"127.0.0.1"};
    std::uint16_t port{502};
    std::uint16_t unit_id{1};
    std::uint16_t register_base{0};
    std::uint32_t decision_timeout_ms{500};
    std::uint32_t response_timeout_ms{100};
    std::uint32_t retries{1};
};

// Physical register layout, offsets from register_base (40001 = offset 0):
//   0-1   sequence_id (uint32, high word first)
//   2     decision code: 0 PASS, 1 FAIL, 2 UNKNOWN/FAULT
//   3     confidence scaled to 0..10000
//   4     model version (low 16 bits)
//   5-6   vision timestamp in epoch milliseconds (uint32, high word first)
//   7     heartbeat toggle
//   8     decision checksum (FNV-1a, 16 bit, non-zero)
//   9     acknowledgement: client clears to 0, PLC sets non-zero
class ModbusPlc final : public IPlc {
public:
    explicit ModbusPlc(ModbusPlcConfig config);
    ~ModbusPlc() override;

    bool connect() override;
    void disconnect() override;
    PlcWriteResult write(const UnitResult& result, std::uint32_t timeout_ms) override;
    bool heartbeat() override;
    std::string name() const override { return "ModbusPlc"; }

    struct Stats {
        std::uint64_t writes{0};
        std::uint64_t acknowledged{0};
        std::uint64_t failures{0};
    };
    Stats stats() const;

private:
    static constexpr std::size_t kRegisterCount = 10;
    static constexpr std::size_t kAckOffset = 9;
    static constexpr std::size_t kHeartbeatOffset = 7;

    bool writeRegisters(const std::array<std::uint16_t, kRegisterCount>& registers,
                        std::string& error);
    bool writeSingle(std::size_t offset, std::uint16_t value, std::string& error);
    bool readRegister(std::size_t offset, std::uint16_t& value, std::string& error);
    static std::uint16_t checksum(SequenceId sequence, Decision decision,
                                  std::uint16_t confidence, std::uint16_t model_version,
                                  std::uint32_t timestamp_ms, std::uint16_t heartbeat);

    ModbusPlcConfig config_;
    void* context_{nullptr};
    bool connected_{false};
    std::uint16_t heartbeat_toggle_{0};
    Stats stats_;
    mutable std::mutex mutex_;
};

std::unique_ptr<IPlc> makeModbusPlc(const ModbusPlcConfig& config);

}  // namespace edge
