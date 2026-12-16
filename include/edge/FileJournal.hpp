#pragma once

#include "Interfaces.hpp"

#include <mutex>
#include <string>

namespace edge {

class FileJournal final : public IJournal {
public:
    explicit FileJournal(std::string path);

    bool open() override;
    void close() override;
    bool append(const UnitResult& result) override;
    std::string name() const override { return "FileJournal"; }

private:
    std::string path_;
    bool open_{false};
    mutable std::mutex mutex_;
};

}  // namespace edge
