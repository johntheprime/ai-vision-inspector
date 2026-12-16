#pragma once

#include "Config.hpp"
#include "Interfaces.hpp"

#include <memory>

namespace edge {

std::unique_ptr<ICamera> makeHikCamera(const EdgeConfig::Camera& config);

}  // namespace edge
