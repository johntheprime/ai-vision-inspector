#include "Types.hpp"

namespace edge {

const char* toString(Decision decision) {
    switch (decision) {
        case Decision::Pass: return "PASS";
        case Decision::Fail: return "FAIL";
        case Decision::Unknown: return "UNKNOWN";
    }
    return "UNKNOWN";
}

}  // namespace edge
