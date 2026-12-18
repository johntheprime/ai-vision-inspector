#include "PgJournal.hpp"
#include "Logger.hpp"

#include <libpq-fe.h>

#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace edge {
namespace {

std::string jsonEscape(const std::string& input) {
    std::string output;
    for (const char c : input) {
        if (c == '"' || c == '\\') output += '\\';
        output += c;
    }
    return output;
}

std::string defectDetailsJson(const std::vector<DefectDetail>& details) {
    std::ostringstream output;
    output << '[';
    for (std::size_t i = 0; i < details.size(); ++i) {
        if (i != 0) output << ',';
        const auto& detail = details[i];
        output << "{\"type\":\"" << jsonEscape(detail.type) << '"'
               << ",\"score\":" << detail.score
               << ",\"threshold\":" << detail.threshold
               << ",\"tile_index\":" << detail.tile_index
               << ",\"tile_rect\":[" << detail.tile_rect.x << ',' << detail.tile_rect.y << ','
               << detail.tile_rect.width << ',' << detail.tile_rect.height << ']'
               << ",\"reason\":\"" << jsonEscape(detail.reason) << "\"}";
    }
    output << ']';
    return output.str();
}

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
        const std::string shadow = result.shadow ? "t" : "f";
        const std::string details = defectDetailsJson(result.defect_details);

        const char* values[10] = {
            sequence.c_str(), result.camera_id.c_str(), decision.c_str(),
            confidence.c_str(), model_version.c_str(), timestamp.c_str(),
            result.reason.c_str(), details.c_str(), published.c_str(), shadow.c_str()
        };

        auto* outcome = PQexecParams(
            connection_,
            "INSERT INTO inspection_results "
            "(sequence, camera_id, decision, confidence, model_version, timestamp_ns, reason, "
            "defect_details, published_to_plc, shadow) "
            "VALUES ($1, $2, $3, $4::real, $5, $6, $7, $8::jsonb, $9, $10)",
            10, nullptr, values, nullptr, nullptr, 0);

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
