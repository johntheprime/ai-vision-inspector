#include "ModbusPlc.hpp"
#include "Logger.hpp"

#include <modbus.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <thread>

namespace edge {

ModbusPlc::ModbusPlc(ModbusPlcConfig config) : config_(std::move(config)) {}

ModbusPlc::~ModbusPlc() {
    disconnect();
}

bool ModbusPlc::connect() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (connected_) return true;

    modbus_t* context = modbus_new_tcp(config_.host.c_str(), config_.port);
    if (context == nullptr) {
        EDGE_LOG_ERROR("ModbusPlc could not allocate a TCP context for "
                       << config_.host << ':' << config_.port);
        return false;
    }

    modbus_set_slave(context, static_cast<int>(config_.unit_id));
    const std::uint32_t timeout_us = std::max<std::uint32_t>(1u, config_.response_timeout_ms) * 1000u;
    modbus_set_response_timeout(context, timeout_us / 1000000u, timeout_us % 1000000u);
    modbus_set_retries(context, static_cast<int>(config_.retries));

    if (modbus_connect(context) == -1) {
        EDGE_LOG_ERROR("ModbusPlc connect to " << config_.host << ':' << config_.port
                       << " failed: " << modbus_strerror(errno));
        modbus_free(context);
        return false;
    }

    context_ = context;
    connected_ = true;
    heartbeat_toggle_ = 0;
    EDGE_LOG_INFO("ModbusPlc connected to " << config_.host << ':' << config_.port
                  << " unit=" << config_.unit_id << " base=" << config_.register_base);
    return true;
}

void ModbusPlc::disconnect() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (context_ != nullptr) {
        modbus_close(static_cast<modbus_t*>(context_));
        modbus_free(static_cast<modbus_t*>(context_));
        context_ = nullptr;
    }
    connected_ = false;
}

std::uint16_t ModbusPlc::checksum(SequenceId sequence, Decision decision,
                                  std::uint16_t confidence, std::uint16_t model_version,
                                  std::uint32_t timestamp_ms, std::uint16_t heartbeat) {
    std::uint16_t value = 0x811Cu;
    const auto mix = [&value](std::uint16_t part) {
        value = static_cast<std::uint16_t>((value ^ part) * 0x0193u);
    };
    mix(static_cast<std::uint16_t>(sequence >> 16));
    mix(static_cast<std::uint16_t>(sequence & 0xFFFFu));
    mix(static_cast<std::uint16_t>(decision));
    mix(confidence);
    mix(model_version);
    mix(static_cast<std::uint16_t>(timestamp_ms >> 16));
    mix(static_cast<std::uint16_t>(timestamp_ms & 0xFFFFu));
    mix(heartbeat);
    return value == 0 ? 1 : value;
}

bool ModbusPlc::writeRegisters(const std::array<std::uint16_t, kRegisterCount>& registers,
                               std::string& error) {
    const int result = modbus_write_registers(
        static_cast<modbus_t*>(context_), static_cast<int>(config_.register_base),
        static_cast<int>(registers.size()),
        const_cast<std::uint16_t*>(registers.data()));
    if (result != static_cast<int>(registers.size())) {
        error = std::string("Modbus write failed: ") + modbus_strerror(errno);
        return false;
    }
    return true;
}

bool ModbusPlc::writeSingle(std::size_t offset, std::uint16_t value, std::string& error) {
    const int result = modbus_write_register(
        static_cast<modbus_t*>(context_),
        static_cast<int>(config_.register_base + offset), value);
    if (result != 1) {
        error = std::string("Modbus write register failed: ") + modbus_strerror(errno);
        return false;
    }
    return true;
}

bool ModbusPlc::readRegister(std::size_t offset, std::uint16_t& value, std::string& error) {
    const int result = modbus_read_registers(
        static_cast<modbus_t*>(context_),
        static_cast<int>(config_.register_base + offset), 1, &value);
    if (result != 1) {
        error = std::string("Modbus ack read failed: ") + modbus_strerror(errno);
        return false;
    }
    return true;
}

PlcWriteResult ModbusPlc::write(const UnitResult& result, std::uint32_t timeout_ms) {
    std::lock_guard<std::mutex> lock(mutex_);
    PlcWriteResult write_result;
    if (!connected_) {
        write_result.note = "not connected";
        ++stats_.failures;
        return write_result;
    }

    const std::uint32_t timestamp_ms = static_cast<std::uint32_t>(result.timestamp_ns / 1000000ULL);
    const std::uint16_t confidence = static_cast<std::uint16_t>(
        std::min(10000.0, std::max(0.0, static_cast<double>(result.confidence) * 10000.0)));
    const std::uint16_t model_version = static_cast<std::uint16_t>(result.model_version);
    const std::uint16_t check = checksum(result.sequence, result.decision, confidence,
                                         model_version, timestamp_ms, heartbeat_toggle_);

    std::array<std::uint16_t, kRegisterCount> registers{};
    registers[0] = static_cast<std::uint16_t>(result.sequence >> 16);
    registers[1] = static_cast<std::uint16_t>(result.sequence & 0xFFFFu);
    registers[2] = static_cast<std::uint16_t>(result.decision);
    registers[3] = confidence;
    registers[4] = model_version;
    registers[5] = static_cast<std::uint16_t>(timestamp_ms >> 16);
    registers[6] = static_cast<std::uint16_t>(timestamp_ms & 0xFFFFu);
    registers[7] = heartbeat_toggle_;
    registers[8] = check;
    registers[9] = 0;  // clear the acknowledgement before publishing a new decision

    std::string error;
    if (!writeRegisters(registers, error)) {
        write_result.note = error;
        ++stats_.failures;
        EDGE_LOG_ERROR(write_result.note << " for unit " << result.sequence);
        return write_result;
    }

    write_result.accepted = true;
    ++stats_.writes;

    const std::uint64_t limit_ms = timeout_ms == 0 ? config_.decision_timeout_ms : timeout_ms;
    const std::uint64_t deadline = nowNs() + limit_ms * 1000000ULL;
    std::uint16_t ack = 0;
    while (nowNs() < deadline) {
        if (!readRegister(kAckOffset, ack, error)) {
            write_result.note = error;
            break;
        }
        if (ack != 0) {
            write_result.acknowledged = true;
            write_result.note = "acknowledged";
            ++stats_.acknowledged;
            return write_result;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }

    if (write_result.note.empty()) write_result.note = "PLC acknowledgement timeout";
    ++stats_.failures;
    EDGE_LOG_WARNING("PLC did not acknowledge unit " << result.sequence << ": "
                     << write_result.note);
    return write_result;
}

bool ModbusPlc::heartbeat() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!connected_) return false;
    heartbeat_toggle_ = static_cast<std::uint16_t>(heartbeat_toggle_ ^ 1u);
    std::string error;
    if (!writeSingle(kHeartbeatOffset, heartbeat_toggle_, error)) {
        ++stats_.failures;
        EDGE_LOG_WARNING(error);
        return false;
    }
    return true;
}

ModbusPlc::Stats ModbusPlc::stats() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return stats_;
}

std::unique_ptr<IPlc> makeModbusPlc(const ModbusPlcConfig& config) {
    return std::make_unique<ModbusPlc>(config);
}

}  // namespace edge
