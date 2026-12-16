#include "Logger.hpp"

#include <iostream>

namespace edge {

Logger& Logger::instance() {
    static Logger logger;
    return logger;
}

void Logger::setLevel(LogLevel level) {
    std::lock_guard<std::mutex> lock(mutex_);
    level_ = level;
}

void Logger::log(LogLevel level, const std::string& message) {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (static_cast<int>(level) < static_cast<int>(level_)) return;

        const char* tag = "INFO";
        switch (level) {
            case LogLevel::Debug: tag = "DEBUG"; break;
            case LogLevel::Info: tag = "INFO"; break;
            case LogLevel::Warning: tag = "WARN"; break;
            case LogLevel::Error: tag = "ERROR"; break;
        }
        std::cerr << "[" << tag << "] " << message << '\n';
    }
}

}  // namespace edge
