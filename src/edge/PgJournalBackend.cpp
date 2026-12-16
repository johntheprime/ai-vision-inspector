#include "PgJournal.hpp"
#include "Logger.hpp"

#include <libpq-fe.h>

#include <string>
#include <utility>

namespace edge {
namespace {

class PgJournal final : public IJournal {
public:
    explicit PgJournal(std::string conninfo) : conninfo_(std::move(conninfo)) {}

    ~PgJournal() override { close(); }

    bool open() override {
        connection_ = PQconnectdb(conninfo_.c_str());
        if (PQstatus(connection_) != CONNECTION_OK) {
            EDGE_LOG_ERROR("PostgreSQL connect failed: " << PQerrorMessage(connection_));
            PQfinish(connection_);
            connection_ = nullptr;
            return false;
        }
        open_ = true;
        EDGE_LOG_INFO("PostgreSQL journal connected");
        return true;
    }

    void close() override {
        if (connection_ != nullptr) {
            PQfinish(connection_);
            connection_ = nullptr;
        }
        open_ = false;
    }

    bool append(const UnitResult& result) override {
        if (!open_ || connection_ == nullptr) return false;

        const std::string sequence = std::to_string(result.sequence);
        const std::string decision = toString(result.decision);
        const std::string confidence = std::to_string(result.confidence);
        const std::string model_version = std::to_string(result.model_version);
        const std::string timestamp = std::to_string(result.timestamp_ns);
        const std::string published = result.published_to_plc ? "t" : "f";

        const char* values[7] = {
            sequence.c_str(), decision.c_str(), confidence.c_str(),
            model_version.c_str(), timestamp.c_str(), result.reason.c_str(),
            published.c_str()
        };

        auto* outcome = PQexecParams(
            connection_,
            "INSERT INTO inspection_results "
            "(sequence, decision, confidence, model_version, timestamp_ns, reason, published_to_plc) "
            "VALUES ($1, $2, $3::real, $4, $5, $6, $7)",
            7, nullptr, values, nullptr, nullptr, 0);

        const bool ok = PQresultStatus(outcome) == PGRES_COMMAND_OK;
        if (!ok) {
            EDGE_LOG_ERROR("PostgreSQL insert failed: " << PQresultErrorMessage(outcome));
        }
        PQclear(outcome);
        return ok;
    }

    std::string name() const override { return "PgJournal"; }

private:
    std::string conninfo_;
    PGconn* connection_{nullptr};
    bool open_{false};
};

}  // namespace

std::unique_ptr<IJournal> makePgJournal(const std::string& conninfo) {
    return std::make_unique<PgJournal>(conninfo);
}

}  // namespace edge
