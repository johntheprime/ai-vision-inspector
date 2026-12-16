#pragma once

#include "Interfaces.hpp"

#include <atomic>
#include <cstdint>
#include <string>

namespace edge {

class LoggingUplink final : public IUplink {
public:
    bool publish(const UnitResult& result) override;
    std::string name() const override { return "LoggingUplink"; }
    std::uint32_t publishCount() const { return count_.load(); }

private:
    std::atomic<std::uint32_t> count_{0};
};

}  // namespace edge
