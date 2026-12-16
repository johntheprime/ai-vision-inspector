#pragma once

#include <mutex>
#include <sstream>
#include <string>

namespace edge {

enum class LogLevel { Debug = 0, Info = 1, Warning = 2, Error = 3 };

class Logger {
public:
    static Logger& instance();
    void setLevel(LogLevel level);
    void log(LogLevel level, const std::string& message);

private:
    Logger() = default;
    LogLevel level_{LogLevel::Info};
    std::mutex mutex_;
};

}  // namespace edge

#define EDGE_LOG_AT(level, message)                       \
    do {                                                  \
        std::ostringstream _edge_log_stream;              \
        _edge_log_stream << message;                      \
        ::edge::Logger::instance().log(level, _edge_log_stream.str()); \
    } while (false)

#define EDGE_LOG_DEBUG(message) EDGE_LOG_AT(::edge::LogLevel::Debug, message)
#define EDGE_LOG_INFO(message) EDGE_LOG_AT(::edge::LogLevel::Info, message)
#define EDGE_LOG_WARNING(message) EDGE_LOG_AT(::edge::LogLevel::Warning, message)
#define EDGE_LOG_ERROR(message) EDGE_LOG_AT(::edge::LogLevel::Error, message)
