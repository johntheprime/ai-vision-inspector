#pragma once

#include "Interfaces.hpp"

#include <memory>
#include <string>

namespace edge {

std::unique_ptr<IJournal> makePgJournal(const std::string& conninfo);

}  // namespace edge
