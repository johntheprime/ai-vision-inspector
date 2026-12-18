#pragma once

#include "Pipeline.hpp"

#include <atomic>
#include <chrono>
#include <cstdint>
#include <string>
#include <thread>

namespace edge {

class ReviewQueue;
class MesOutbox;

struct HttpResponse {
    int status{200};
    std::string content_type{"application/json; charset=utf-8"};
    std::string body;
};

class HttpServer {
public:
    HttpServer(const Pipeline& pipeline,
               std::string host,
               std::uint16_t port,
               std::string static_root,
               std::string camera_name,
               std::string inference_name,
               std::string plc_name,
               ReviewQueue* review = nullptr,
               MesOutbox* mes = nullptr);

    ~HttpServer();

    bool start();
    void stop();
    HttpResponse handle(const std::string& method, const std::string& target) const;
    HttpResponse handle(const std::string& method, const std::string& target,
                        const std::string& body) const;

private:
    void serveLoop();
    HttpResponse statusResponse() const;
    HttpResponse resultsResponse(const std::string& query) const;
    HttpResponse defectsResponse(const std::string& query) const;
    HttpResponse metricsResponse() const;
    HttpResponse reviewResponse(const std::string& query) const;
    HttpResponse reviewDispositionResponse(SequenceId sequence, const std::string& body) const;
    HttpResponse mesResponse(const std::string& query) const;

    const Pipeline& pipeline_;
    std::string host_;
    std::uint16_t port_;
    std::string static_root_;
    std::string camera_name_;
    std::string inference_name_;
    std::string plc_name_;
    ReviewQueue* review_{nullptr};
    MesOutbox* mes_{nullptr};

    std::chrono::steady_clock::time_point started_{std::chrono::steady_clock::now()};
    int listen_fd_{-1};
    std::atomic<bool> running_{false};
    std::thread thread_;
};

}  // namespace edge
