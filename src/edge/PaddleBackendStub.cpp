#include "PaddleBackend.hpp"

#include <stdexcept>

namespace edge {

std::unique_ptr<IInference> makePaddleInference(const EdgeConfig::Inference&) {
    throw std::runtime_error(
        "Paddle Inference C++ backend was not built. Reconfigure with "
        "-DEDGE_WITH_PADDLE=ON -DPADDLE_ROOT=<path to paddle_inference>.");
}

}  // namespace edge
