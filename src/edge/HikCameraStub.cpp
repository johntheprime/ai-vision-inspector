#include "HikCamera.hpp"

#include <stdexcept>

namespace edge {

std::unique_ptr<ICamera> makeHikCamera(const EdgeConfig::Camera&) {
    throw std::runtime_error(
        "Hikvision MVS camera backend was not built. Reconfigure with "
        "-DEDGE_WITH_HIK=ON -DHIK_ROOT=<path to MVS SDK>.");
}

}  // namespace edge
