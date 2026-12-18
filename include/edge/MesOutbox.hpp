#pragma once

#include "ReviewQueue.hpp"
#include "Types.hpp"

#include <cstddef>
#include <mutex>
#include <string>
#include <vector>

namespace edge {

// Append-only MES/eBR export spool. Records are stored as newline-delimited
// JSON with a stable schema (`ebr.inspection.v1`) so an MES/eBR connector can
// pull them by offset without depending on the in-memory ring buffer.
class MesOutbox {
public:
    struct Page {
        std::vector<std::string> records;
        std::size_t total{0};
    };

    MesOutbox(std::string path, std::string line_id = "LINE-01");

    bool open();
    void close();

    void append(const UnitResult& result);
    void appendReview(const ReviewItem& item);

    Page readFrom(std::size_t since, std::size_t limit) const;
    std::size_t count() const;
    const std::string& lineId() const { return line_id_; }
    const std::string& path() const { return path_; }

private:
    void appendLineLocked(const std::string& line);

    std::string path_;
    std::string line_id_;
    bool open_{false};
    mutable std::mutex mutex_;
};

}  // namespace edge
