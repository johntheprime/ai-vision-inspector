#pragma once

#include "Config.hpp"
#include "Interfaces.hpp"

#include <memory>

namespace edge {

std::unique_ptr<IInference> makePaddleInference(const EdgeConfig::Inference& config);

}  // namespace edge
