#pragma once

#include "Types.hpp"

#include <optional>
#include <string>

namespace edge {

class ICamera {
public:
    virtual ~ICamera() = default;
    virtual bool open() = 0;
    virtual void close() = 0;
    virtual std::optional<Image> grab(std::uint32_t timeout_ms) = 0;
    virtual std::string name() const = 0;
};

class IInference {
public:
    virtual ~IInference() = default;
    virtual bool load(const std::string& model_path, std::uint32_t model_version) = 0;
    virtual bool infer(const std::vector<Tile>& tiles, std::vector<TileScores>& out) = 0;
    virtual std::uint32_t modelVersion() const = 0;
    virtual std::string name() const = 0;
};

struct PlcWriteResult {
    bool accepted{false};
    bool acknowledged{false};
    std::string note;
};

class IPlc {
public:
    virtual ~IPlc() = default;
    virtual bool connect() = 0;
    virtual void disconnect() = 0;
    virtual PlcWriteResult write(const UnitResult& result, std::uint32_t timeout_ms) = 0;
    virtual bool heartbeat() = 0;
    virtual std::string name() const = 0;
};

class IJournal {
public:
    virtual ~IJournal() = default;
    virtual bool open() = 0;
    virtual void close() = 0;
    virtual bool append(const UnitResult& result) = 0;
    virtual std::string name() const = 0;
};

class IUplink {
public:
    virtual ~IUplink() = default;
    virtual bool publish(const UnitResult& result) = 0;
    virtual std::string name() const = 0;
};

}  // namespace edge
