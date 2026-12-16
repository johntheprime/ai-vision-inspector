// Compile-gated integration test: requires -DEDGE_WITH_MODBUS=ON and libmodbus.
// Starts a small Modbus TCP slave that echoes a non-zero acknowledgement.
#include "ModbusPlc.hpp"
#include "Types.hpp"
#include "test_support.hpp"

#include <modbus.h>

#include <atomic>
#include <cstdint>
#include <thread>

int main() {
    constexpr int kPort = 15020;

    modbus_t* server = modbus_new_tcp("127.0.0.1", kPort);
    if (server == nullptr) return 2;
    modbus_set_slave(server, 1);
    modbus_mapping_t* mapping = modbus_mapping_new_start_address(0, 0, 0, 0, 0, 10, 0, 0);
    if (mapping == nullptr) {
        modbus_free(server);
        return 2;
    }

    int listen_fd = modbus_tcp_listen(server, 1);
    if (listen_fd == -1) {
        modbus_mapping_free(mapping);
        modbus_free(server);
        return 2;
    }

    std::atomic<bool> running{true};
    std::thread slave([&]() {
        if (modbus_tcp_accept(server, &listen_fd) == -1) return;
        std::uint8_t query[MODBUS_TCP_MAX_ADU_LENGTH];
        while (running.load()) {
            const int length = modbus_receive(server, query);
            if (length <= 0) break;
            modbus_reply(server, query, length, mapping);
            // A real PLC sets 40010 after latching the decision block.
            if (mapping->tab_registers[9] == 0) mapping->tab_registers[9] = 1;
        }
    });
    slave.detach();

    edge::ModbusPlcConfig config;
    config.host = "127.0.0.1";
    config.port = kPort;
    config.unit_id = 1;
    config.decision_timeout_ms = 500;
    config.response_timeout_ms = 50;
    config.retries = 0;

    edge::ModbusPlc plc(config);
    EDGE_CHECK(plc.connect());

    edge::UnitResult result;
    result.sequence = 0x12345678u;
    result.decision = edge::Decision::Fail;
    result.confidence = 0.8f;
    result.model_version = 3;
    result.timestamp_ns = edge::nowNs();

    const auto write = plc.write(result, 500);
    EDGE_CHECK(write.accepted);
    EDGE_CHECK(write.acknowledged);
    EDGE_CHECK(mapping->tab_registers[0] == 0x1234u);
    EDGE_CHECK(mapping->tab_registers[1] == 0x5678u);
    EDGE_CHECK(mapping->tab_registers[2] == 1);
    EDGE_CHECK(mapping->tab_registers[3] == 8000);
    EDGE_CHECK(mapping->tab_registers[4] == 3);
    EDGE_CHECK(mapping->tab_registers[9] == 1);

    EDGE_CHECK(plc.heartbeat());
    EDGE_CHECK(mapping->tab_registers[7] == 1);
    EDGE_CHECK(plc.heartbeat());
    EDGE_CHECK(mapping->tab_registers[7] == 0);

    const auto stats = plc.stats();
    EDGE_CHECK(stats.writes == 1);
    EDGE_CHECK(stats.acknowledged == 1);
    EDGE_CHECK(stats.failures == 0);

    plc.disconnect();
    running.store(false);
    return edge::test::report("test_modbus");
}
