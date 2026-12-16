#pragma once

#include <iostream>

namespace edge::test {

inline int& failureCount() {
    static int count = 0;
    return count;
}

inline int report(const char* name) {
    if (failureCount() == 0) {
        std::cout << name << ": PASS\n";
        return 0;
    }
    std::cerr << name << ": FAIL (" << failureCount() << " checks)\n";
    return 1;
}

}  // namespace edge::test

#define EDGE_CHECK(condition)                                                     \
    do {                                                                          \
        if (!(condition)) {                                                       \
            std::cerr << "  FAIL " << __FILE__ << ":" << __LINE__ << ": "         \
                      << #condition << '\n';                                      \
            ++::edge::test::failureCount();                                       \
        }                                                                         \
    } while (false)
