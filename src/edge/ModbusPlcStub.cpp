#include "ModbusPlc.hpp"

#include <stdexcept>

namespace edge {

std::unique_ptr<IPlc> makeModbusPlc(const ModbusPlcConfig&) {
    throw std::runtime_error(
        "Modbus TCP PLC backend was not built. Reconfigure with "
        "-DEDGE_WITH_MODBUS=ON -DMODBUS_ROOT=<libmodbus root>.");
}

}  // namespace edge
