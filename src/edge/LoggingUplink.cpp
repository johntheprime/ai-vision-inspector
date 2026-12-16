#include "LoggingUplink.hpp"

#include "Logger.hpp"

namespace edge {

bool LoggingUplink::publish(const UnitResult& result) {
    count_.fetch_add(1);
    EDGE_LOG_DEBUG("uplink queued unit " << result.sequence << " decision " << toString(result.decision));
    return true;
}

}  // namespace edge
