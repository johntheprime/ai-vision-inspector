#pragma once

#include "Config.hpp"
#include "Interfaces.hpp"

#include <memory>

namespace edge {

std::unique_ptr<ICamera> makeCamera(const EdgeConfig::Camera& config);
std::unique_ptr<IInference> makeInference(const EdgeConfig::Inference& config);
std::unique_ptr<IPlc> makePlc(const EdgeConfig::Plc& config);
std::unique_ptr<IJournal> makeJournal(const EdgeConfig& config);
std::unique_ptr<IUplink> makeUplink();

}  // namespace edge
