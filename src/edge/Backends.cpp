#include "Backends.hpp"

#include "FileJournal.hpp"
#include "HikCamera.hpp"
#include "LoggingUplink.hpp"
#include "ModbusPlc.hpp"
#include "PaddleBackend.hpp"
#include "PgJournal.hpp"
#include "SimCamera.hpp"
#include "SimInference.hpp"
#include "SimPlc.hpp"

#include <stdexcept>

namespace edge {

std::unique_ptr<ICamera> makeCamera(const EdgeConfig::Camera& config) {
    if (config.backend == "hik" || config.backend == "hikvision" || config.backend == "mvs") {
        return makeHikCamera(config);
    }
    if (config.backend == "sim") {
        return std::make_unique<SimCamera>(config.width, config.height, config.defect_rate);
    }
    throw std::runtime_error("unknown camera backend: " + config.backend);
}

std::unique_ptr<IInference> makeInference(const EdgeConfig::Inference& config) {
    if (config.backend == "paddle" || config.backend == "paddle_inference") {
        return makePaddleInference(config);
    }
    if (config.backend == "sim") {
        auto inference = std::make_unique<SimInference>(config.model_version);
        if (!inference->load(config.model_path, config.model_version)) {
            throw std::runtime_error("simulated inference failed to load model");
        }
        return inference;
    }
    throw std::runtime_error("unknown inference backend: " + config.backend);
}

std::unique_ptr<IPlc> makePlc(const EdgeConfig::Plc& config) {
    if (config.backend == "modbus" || config.backend == "modbus_tcp") {
        ModbusPlcConfig modbus;
        modbus.host = config.host;
        modbus.port = config.port;
        modbus.unit_id = config.unit_id;
        modbus.register_base = config.register_base;
        modbus.decision_timeout_ms = config.decision_timeout_ms;
        modbus.response_timeout_ms = config.response_timeout_ms;
        modbus.retries = config.retries;
        return makeModbusPlc(modbus);
    }
    if (config.backend == "sim") {
        return std::make_unique<SimPlc>(config.decision_timeout_ms);
    }
    throw std::runtime_error("unknown PLC backend: " + config.backend);
}

std::unique_ptr<IJournal> makeJournal(const EdgeConfig& config) {
    if (config.database.backend == "postgres" || config.database.backend == "pg") {
        return makePgJournal(config.database.conninfo);
    }
    return std::make_unique<FileJournal>(config.runtime.journal_path);
}

std::unique_ptr<IUplink> makeUplink() {
    return std::make_unique<LoggingUplink>();
}

}  // namespace edge
