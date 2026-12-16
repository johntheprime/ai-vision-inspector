#include "PgJournal.hpp"

#include <stdexcept>

namespace edge {

std::unique_ptr<IJournal> makePgJournal(const std::string&) {
    throw std::runtime_error(
        "PostgreSQL journal backend was not built. Reconfigure with "
        "-DEDGE_WITH_PG=ON -DPG_ROOT=<libpq root>.");
}

}  // namespace edge
