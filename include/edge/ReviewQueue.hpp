#pragma once

#include "Types.hpp"

#include <cstddef>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

namespace edge {

struct ReviewRequest {
    std::string disposition;  // PASS or FAIL — the human physical disposition
    std::string operator_id;
    std::string reason;
    std::string meaning{"human disposition"};
};

struct ReviewItem {
    SequenceId sequence{0};
    std::string camera_id;
    Decision model_decision{Decision::Unknown};
    float confidence{0.0f};
    std::uint32_t model_version{0};
    TimestampNs timestamp_ns{0};
    std::string reason;
    bool shadow{false};
    std::vector<DefectDetail> defects;
    std::string status{"pending"};  // pending | reviewed
    std::string disposition;        // PASS | FAIL
    std::string operator_id;
    std::string review_reason;
    std::string meaning;
    std::string signature;
    TimestampNs reviewed_at_ns{0};
};

// Append-only human review queue for shadow-mode and UNKNOWN units.
// Queued and reviewed events persist to a JSONL file and reload on open.
// A disposition is bound to an HMAC-SHA256 e-signature over sequence,
// disposition, operator, reason, meaning and timestamp.
class ReviewQueue {
public:
    ReviewQueue(std::string path, std::string signing_key, std::size_t max_items = 500);

    bool open();
    void close();

    void observe(const UnitResult& result);
    bool disposition(SequenceId sequence, const ReviewRequest& request,
                     std::string& error, ReviewItem* updated = nullptr);

    std::vector<ReviewItem> pending() const;
    std::vector<ReviewItem> all() const;
    std::optional<ReviewItem> find(SequenceId sequence) const;
    std::size_t pendingCount() const;
    std::size_t reviewedCount() const;
    const std::string& path() const { return path_; }

    bool verify(const ReviewItem& item) const;

    static std::string signingPayload(const ReviewItem& item,
                                      const std::string& disposition,
                                      const std::string& operator_id,
                                      const std::string& reason,
                                      const std::string& meaning,
                                      TimestampNs reviewed_at_ns);

private:
    void appendEventLocked(const std::string& line);

    std::string path_;
    std::string signing_key_;
    std::size_t max_items_;
    bool open_{false};
    mutable std::mutex mutex_;
    std::vector<ReviewItem> items_;
};

}  // namespace edge
