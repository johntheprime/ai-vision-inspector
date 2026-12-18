#include "HttpServer.hpp"

#include "Logger.hpp"
#include "MesOutbox.hpp"
#include "ReviewQueue.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <fstream>
#include <sstream>
#include <string>

namespace edge {
namespace {

std::string jsonEscape(const std::string& input) {
    std::string output;
    output.reserve(input.size());
    for (const char c : input) {
        switch (c) {
            case '"': output += "\\\""; break;
            case '\\': output += "\\\\"; break;
            case '\n': output += " "; break;
            case '\r': output += " "; break;
            default: output += c; break;
        }
    }
    return output;
}

void appendDefects(std::ostringstream& body, const std::vector<DefectDetail>& details) {
    body << '[';
    for (std::size_t i = 0; i < details.size(); ++i) {
        if (i != 0) body << ',';
        const auto& detail = details[i];
        body << "{\"type\":\"" << jsonEscape(detail.type) << '"'
             << ",\"score\":" << detail.score
             << ",\"threshold\":" << detail.threshold
             << ",\"tile_index\":" << detail.tile_index
             << ",\"tile_rect\":[" << detail.tile_rect.x << ',' << detail.tile_rect.y << ','
             << detail.tile_rect.width << ',' << detail.tile_rect.height << ']'
             << ",\"reason\":\"" << jsonEscape(detail.reason) << "\"}";
    }
    body << ']';
}

std::size_t queryLimit(const std::string& query) {
    const auto limit_pos = query.find("limit=");
    if (limit_pos == std::string::npos) return 20;
    const auto end = query.find('&', limit_pos);
    return static_cast<std::size_t>(
        std::stoul(query.substr(limit_pos + 6, end == std::string::npos ? std::string::npos : end - limit_pos - 6)));
}

std::string queryParam(const std::string& query, const std::string& key) {
    const auto marker = key + "=";
    const auto pos = query.find(marker);
    if (pos == std::string::npos) return {};
    const auto end = query.find('&', pos);
    return query.substr(pos + marker.size(),
                        end == std::string::npos ? std::string::npos : end - pos - marker.size());
}

std::string unescapeJson(const std::string& input) {
    std::string output;
    output.reserve(input.size());
    for (std::size_t i = 0; i < input.size(); ++i) {
        if (input[i] != '\\' || i + 1 >= input.size()) {
            output += input[i];
            continue;
        }
        const char next = input[++i];
        switch (next) {
            case 'n': output += '\n'; break;
            case 'r': output += '\r'; break;
            case 't': output += '\t'; break;
            case '"': output += '"'; break;
            case '\\': output += '\\'; break;
            default: output += next; break;
        }
    }
    return output;
}

// Extract a flat string field from a small JSON request body.
std::string bodyField(const std::string& body, const std::string& key) {
    const auto marker = "\"" + key + "\"";
    auto pos = body.find(marker);
    if (pos == std::string::npos) return {};
    pos = body.find(':', pos + marker.size());
    if (pos == std::string::npos) return {};
    ++pos;
    while (pos < body.size() && (body[pos] == ' ' || body[pos] == '\t' ||
                                 body[pos] == '\n' || body[pos] == '\r')) {
        ++pos;
    }
    if (pos >= body.size() || body[pos] != '"') return {};
    ++pos;
    std::string raw;
    while (pos < body.size()) {
        if (body[pos] == '\\' && pos + 1 < body.size()) {
            raw += body[pos];
            raw += body[pos + 1];
            pos += 2;
            continue;
        }
        if (body[pos] == '"') break;
        raw += body[pos++];
    }
    return unescapeJson(raw);
}

const char* reasonPhrase(int status) {
    switch (status) {
        case 200: return "OK";
        case 400: return "Bad Request";
        case 403: return "Forbidden";
        case 404: return "Not Found";
        case 405: return "Method Not Allowed";
        default: return "Internal Server Error";
    }
}

std::string contentType(const std::string& path) {
    const auto dot = path.find_last_of('.');
    if (dot == std::string::npos) return "application/octet-stream";
    const auto extension = path.substr(dot);
    if (extension == ".html" || extension == ".htm") return "text/html; charset=utf-8";
    if (extension == ".js") return "text/javascript; charset=utf-8";
    if (extension == ".css") return "text/css; charset=utf-8";
    if (extension == ".json") return "application/json; charset=utf-8";
    if (extension == ".svg") return "image/svg+xml";
    if (extension == ".png") return "image/png";
    if (extension == ".ico") return "image/x-icon";
    return "application/octet-stream";
}

std::string readRequest(int client) {
    char buffer[4096];
    std::string request;
    bool headers_complete = false;
    std::size_t header_end = std::string::npos;
    std::size_t content_length = 0;

    while (request.size() < 131072) {
        const auto received = ::recv(client, buffer, sizeof(buffer), 0);
        if (received <= 0) break;
        request.append(buffer, static_cast<std::size_t>(received));
        if (!headers_complete) {
            header_end = request.find("\r\n\r\n");
            if (header_end == std::string::npos) continue;
            headers_complete = true;
            const std::string headers = request.substr(0, header_end);
            std::string lowered;
            lowered.reserve(headers.size());
            for (const char c : headers) {
                lowered += static_cast<char>((c >= 'A' && c <= 'Z') ? (c - 'A' + 'a') : c);
            }
            const auto cl = lowered.find("content-length:");
            if (cl != std::string::npos) {
                const auto end = lowered.find("\r\n", cl);
                try {
                    content_length = static_cast<std::size_t>(std::stoul(
                        lowered.substr(cl + 15, end == std::string::npos ? std::string::npos : end - cl - 15)));
                } catch (const std::exception&) {
                    content_length = 0;
                }
            }
            if (content_length == 0) break;
        }
        if (headers_complete && header_end != std::string::npos &&
            request.size() >= header_end + 4 + content_length) {
            break;
        }
    }
    return request;
}

bool sendAll(int client, const std::string& data) {
    std::size_t sent = 0;
    while (sent < data.size()) {
        const auto count = ::send(client, data.data() + sent, data.size() - sent, 0);
        if (count <= 0) return false;
        sent += static_cast<std::size_t>(count);
    }
    return true;
}

}  // namespace

HttpServer::HttpServer(const Pipeline& pipeline,
                       std::string host,
                       std::uint16_t port,
                       std::string static_root,
                       std::string camera_name,
                       std::string inference_name,
                       std::string plc_name,
                       ReviewQueue* review,
                       MesOutbox* mes)
    : pipeline_(pipeline),
      host_(std::move(host)),
      port_(port),
      static_root_(std::move(static_root)),
      camera_name_(std::move(camera_name)),
      inference_name_(std::move(inference_name)),
      plc_name_(std::move(plc_name)),
      review_(review),
      mes_(mes) {}

HttpServer::~HttpServer() {
    stop();
}

HttpResponse HttpServer::statusResponse() const {
    const auto stats = pipeline_.stats();
    const auto recent = pipeline_.recentResults(1);
    const auto uptime = std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::steady_clock::now() - started_).count();

    std::ostringstream body;
    body << "{\"service\":\"edge_inspector\",\"running\":true"
         << ",\"uptime_s\":" << uptime
         << ",\"total\":" << stats.total
         << ",\"pass\":" << stats.pass
         << ",\"fail\":" << stats.fail
         << ",\"unknown\":" << stats.unknown
         << ",\"pass_rate\":" << (stats.total == 0 ? 0.0 : static_cast<double>(stats.pass) / stats.total)
         << ",\"model_version\":" << (recent.empty() ? 0 : recent.front().model_version)
         << ",\"camera\":\"" << jsonEscape(camera_name_) << "\""
         << ",\"inference\":\"" << jsonEscape(inference_name_) << "\""
         << ",\"plc\":\"" << jsonEscape(plc_name_) << "\""
         << ",\"plc_healthy\":" << (pipeline_.plcHealthy() ? "true" : "false")
         << ",\"shadow_mode\":" << (pipeline_.shadowMode() ? "true" : "false")
         << ",\"last_decision\":\"" << (recent.empty() ? "NONE" : toString(recent.front().decision)) << "\""
         << ",\"last_sequence\":" << (recent.empty() ? 0 : recent.front().sequence)
         << ",\"review_pending\":" << (review_ ? review_->pendingCount() : 0)
         << "}";
    return HttpResponse{200, "application/json; charset=utf-8", body.str()};
}

HttpResponse HttpServer::resultsResponse(const std::string& query) const {
    std::size_t limit = 20;
    try {
        limit = queryLimit(query);
    } catch (const std::exception&) {
        return HttpResponse{400, "application/json; charset=utf-8", "{\"error\":\"invalid limit\"}"};
    }
    limit = std::max<std::size_t>(1, std::min<std::size_t>(limit, 200));
    const auto results = pipeline_.recentResults(limit);

    std::ostringstream body;
    body << '[';
    for (std::size_t i = 0; i < results.size(); ++i) {
        if (i != 0) body << ',';
        const auto& result = results[i];
        body << "{\"sequence\":" << result.sequence
             << ",\"camera\":\"" << jsonEscape(result.camera_id) << "\""
             << ",\"decision\":\"" << toString(result.decision) << "\""
             << ",\"confidence\":" << result.confidence
             << ",\"model_version\":" << result.model_version
             << ",\"timestamp_ns\":" << result.timestamp_ns
             << ",\"reason\":\"" << jsonEscape(result.reason) << "\""
             << ",\"defects\":";
        appendDefects(body, result.defect_details);
        body << ",\"published_to_plc\":" << (result.published_to_plc ? "true" : "false")
             << ",\"shadow\":" << (result.shadow ? "true" : "false")
             << '}';
    }
    body << ']';
    return HttpResponse{200, "application/json; charset=utf-8", body.str()};
}

HttpResponse HttpServer::defectsResponse(const std::string& query) const {
    std::size_t limit = 20;
    try {
        limit = queryLimit(query);
    } catch (const std::exception&) {
        return HttpResponse{400, "application/json; charset=utf-8", "{\"error\":\"invalid limit\"}"};
    }
    limit = std::max<std::size_t>(1, std::min<std::size_t>(limit, 200));

    std::vector<UnitResult> defects;
    for (const auto& result : pipeline_.recentResults(500)) {
        if (result.decision != Decision::Pass) defects.push_back(result);
        if (defects.size() >= limit) break;
    }

    std::ostringstream body;
    body << '[';
    for (std::size_t i = 0; i < defects.size(); ++i) {
        if (i != 0) body << ',';
        const auto& result = defects[i];
        body << "{\"sequence\":" << result.sequence
             << ",\"camera\":\"" << jsonEscape(result.camera_id) << "\""
             << ",\"decision\":\"" << toString(result.decision) << "\""
             << ",\"confidence\":" << result.confidence
             << ",\"model_version\":" << result.model_version
             << ",\"timestamp_ns\":" << result.timestamp_ns
             << ",\"reason\":\"" << jsonEscape(result.reason) << "\""
             << ",\"defects\":";
        appendDefects(body, result.defect_details);
        body << ",\"shadow\":" << (result.shadow ? "true" : "false") << '}';
    }
    body << ']';
    return HttpResponse{200, "application/json; charset=utf-8", body.str()};
}

HttpResponse HttpServer::metricsResponse() const {
    const auto stats = pipeline_.stats();
    const auto uptime = std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::steady_clock::now() - started_).count();

    std::ostringstream body;
    body << "# HELP edge_units_total Units decided, by decision.\n"
         << "# TYPE edge_units_total counter\n"
         << "edge_units_total{decision=\"PASS\"} " << stats.pass << '\n'
         << "edge_units_total{decision=\"FAIL\"} " << stats.fail << '\n'
         << "edge_units_total{decision=\"UNKNOWN\"} " << stats.unknown << '\n'
         << "# HELP edge_units_per_minute Units decided in the last 60 seconds.\n"
         << "# TYPE edge_units_per_minute gauge\n"
         << "edge_units_per_minute " << pipeline_.unitsPerMinute() << '\n'
         << "# HELP edge_uptime_seconds Process uptime.\n"
         << "# TYPE edge_uptime_seconds gauge\n"
         << "edge_uptime_seconds " << uptime << '\n'
         << "# HELP edge_shadow_mode 1 when shadow mode is active (no PLC actuation).\n"
         << "# TYPE edge_shadow_mode gauge\n"
         << "edge_shadow_mode " << (pipeline_.shadowMode() ? 1 : 0) << '\n'
         << "# HELP edge_plc_healthy 1 when the PLC heartbeat is healthy.\n"
         << "# TYPE edge_plc_healthy gauge\n"
         << "edge_plc_healthy " << (pipeline_.plcHealthy() ? 1 : 0) << '\n'
         << "# HELP edge_model_version_info Active inference model version.\n"
         << "# TYPE edge_model_version_info gauge\n"
         << "edge_model_version_info{version=\"" << pipeline_.modelVersion() << "\"} 1\n"
         << "# HELP edge_plc_errors_total PLC write/heartbeat fail-closed events.\n"
         << "# TYPE edge_plc_errors_total counter\n"
         << "edge_plc_errors_total " << stats.plc_errors << '\n'
         << "# HELP edge_camera_timeouts_total Camera grab timeouts.\n"
         << "# TYPE edge_camera_timeouts_total counter\n"
         << "edge_camera_timeouts_total " << stats.camera_timeouts << '\n'
         << "# HELP edge_camera_qc_failures_total Frames rejected by image quality checks.\n"
         << "# TYPE edge_camera_qc_failures_total counter\n"
         << "edge_camera_qc_failures_total " << stats.camera_qc_failures << '\n'
         << "# HELP edge_preprocessing_failures_total Units with no generated tiles.\n"
         << "# TYPE edge_preprocessing_failures_total counter\n"
         << "edge_preprocessing_failures_total " << stats.preprocessing_failures << '\n'
         << "# HELP edge_inference_failures_total Inference failures.\n"
         << "# TYPE edge_inference_failures_total counter\n"
         << "edge_inference_failures_total " << stats.inference_failures << '\n'
         << "# HELP edge_deadline_misses_total Decisions past the decision deadline.\n"
         << "# TYPE edge_deadline_misses_total counter\n"
         << "edge_deadline_misses_total " << stats.deadline_misses << '\n'
         << "# HELP edge_journal_failures_total Journal append failures.\n"
         << "# TYPE edge_journal_failures_total counter\n"
         << "edge_journal_failures_total " << stats.journal_failures << '\n'
         << "# HELP edge_uplink_failures_total Uplink publish failures.\n"
         << "# TYPE edge_uplink_failures_total counter\n"
         << "edge_uplink_failures_total " << stats.uplink_failures << '\n'
         << "# HELP edge_review_pending Units awaiting human disposition.\n"
         << "# TYPE edge_review_pending gauge\n"
         << "edge_review_pending " << (review_ ? review_->pendingCount() : 0) << '\n'
         << "# HELP edge_review_reviewed_total Units with a signed disposition.\n"
         << "# TYPE edge_review_reviewed_total counter\n"
         << "edge_review_reviewed_total " << (review_ ? review_->reviewedCount() : 0) << '\n'
         << "# HELP edge_decision_latency_seconds Trigger-to-emit decision latency.\n"
         << "# TYPE edge_decision_latency_seconds histogram\n";
    for (std::size_t i = 0; i < kDecisionLatencyBucketsSeconds.size(); ++i) {
        body << "edge_decision_latency_seconds_bucket{le=\""
             << kDecisionLatencyBucketsSeconds[i] << "\"} " << stats.latency_buckets[i] << '\n';
    }
    body << "edge_decision_latency_seconds_bucket{le=\"+Inf\"} " << stats.latency_count << '\n'
         << "edge_decision_latency_seconds_sum " << stats.latency_sum_seconds << '\n'
         << "edge_decision_latency_seconds_count " << stats.latency_count << '\n';
    return HttpResponse{200, "text/plain; version=0.0.4; charset=utf-8", body.str()};
}

void appendReviewItem(std::ostringstream& body, const ReviewItem& item, bool signature_valid) {
    body << "{\"sequence\":" << item.sequence
         << ",\"camera\":\"" << jsonEscape(item.camera_id) << "\""
         << ",\"decision\":\"" << toString(item.model_decision) << "\""
         << ",\"confidence\":" << item.confidence
         << ",\"model_version\":" << item.model_version
         << ",\"timestamp_ns\":" << item.timestamp_ns
         << ",\"reason\":\"" << jsonEscape(item.reason) << "\""
         << ",\"shadow\":" << (item.shadow ? "true" : "false")
         << ",\"status\":\"" << jsonEscape(item.status) << "\""
         << ",\"disposition\":\"" << jsonEscape(item.disposition) << "\""
         << ",\"operator\":\"" << jsonEscape(item.operator_id) << "\""
         << ",\"review_reason\":\"" << jsonEscape(item.review_reason) << "\""
         << ",\"meaning\":\"" << jsonEscape(item.meaning) << "\""
         << ",\"signature\":\"" << jsonEscape(item.signature) << "\""
         << ",\"signature_valid\":" << (signature_valid ? "true" : "false")
         << ",\"reviewed_at_ns\":" << item.reviewed_at_ns
         << ",\"defects\":";
    appendDefects(body, item.defects);
    body << '}';
}

HttpResponse HttpServer::reviewResponse(const std::string& query) const {
    if (!review_) {
        return HttpResponse{200, "application/json; charset=utf-8", "[]"};
    }
    std::string status_filter = queryParam(query, "status");
    if (status_filter.empty()) status_filter = "pending";
    std::size_t limit = 50;
    try {
        limit = queryLimit(query);
    } catch (const std::exception&) {
        return HttpResponse{400, "application/json; charset=utf-8", "{\"error\":\"invalid limit\"}"};
    }
    limit = std::max<std::size_t>(1, std::min<std::size_t>(limit, 200));

    auto items = review_->all();
    std::vector<ReviewItem> filtered;
    for (const auto& item : items) {
        if (status_filter == "all" || item.status == status_filter) filtered.push_back(item);
    }
    if (filtered.size() > limit) filtered.resize(limit);

    std::ostringstream body;
    body << '[';
    for (std::size_t i = 0; i < filtered.size(); ++i) {
        if (i != 0) body << ',';
        appendReviewItem(body, filtered[i], review_->verify(filtered[i]));
    }
    body << ']';
    return HttpResponse{200, "application/json; charset=utf-8", body.str()};
}

HttpResponse HttpServer::reviewDispositionResponse(SequenceId sequence, const std::string& body) const {
    if (!review_) {
        return HttpResponse{404, "application/json; charset=utf-8", "{\"error\":\"review queue disabled\"}"};
    }
    ReviewRequest request;
    request.disposition = bodyField(body, "disposition");
    request.operator_id = bodyField(body, "operator");
    request.reason = bodyField(body, "reason");
    const auto meaning = bodyField(body, "meaning");
    if (!meaning.empty()) request.meaning = meaning;

    std::string error;
    ReviewItem updated;
    if (!review_->disposition(sequence, request, error, &updated)) {
        int status = 400;
        if (error.find("not found") != std::string::npos) status = 404;
        else if (error.find("already reviewed") != std::string::npos) status = 409;
        return HttpResponse{status, "application/json; charset=utf-8",
                            "{\"error\":\"" + jsonEscape(error) + "\"}"};
    }
    std::ostringstream output;
    appendReviewItem(output, updated, review_->verify(updated));
    if (mes_) mes_->appendReview(updated);
    return HttpResponse{200, "application/json; charset=utf-8", output.str()};
}

HttpResponse HttpServer::mesResponse(const std::string& query) const {
    if (!mes_) {
        return HttpResponse{404, "application/json; charset=utf-8", "{\"error\":\"MES export disabled\"}"};
    }
    std::size_t since = 0;
    std::size_t limit = 100;
    try {
        const auto since_text = queryParam(query, "since");
        if (!since_text.empty()) since = static_cast<std::size_t>(std::stoull(since_text));
        if (query.find("limit=") != std::string::npos) limit = queryLimit(query);
    } catch (const std::exception&) {
        return HttpResponse{400, "application/json; charset=utf-8", "{\"error\":\"invalid since or limit\"}"};
    }
    limit = std::max<std::size_t>(1, std::min<std::size_t>(limit, 500));
    const auto page = mes_->readFrom(since, limit);

    std::ostringstream body;
    body << "{\"schema\":\"ebr.inspection.v1\""
         << ",\"line_id\":\"" << jsonEscape(mes_->lineId()) << "\""
         << ",\"total\":" << page.total
         << ",\"since\":" << since
         << ",\"next_since\":" << (since + page.records.size())
         << ",\"records\":[";
    for (std::size_t i = 0; i < page.records.size(); ++i) {
        if (i != 0) body << ',';
        body << page.records[i];
    }
    body << "]}";
    return HttpResponse{200, "application/json; charset=utf-8", body.str()};
}

HttpResponse HttpServer::handle(const std::string& method, const std::string& target) const {
    return handle(method, target, std::string());
}

HttpResponse HttpServer::handle(const std::string& method, const std::string& target,
                                const std::string& body) const {
    const auto query_pos = target.find('?');
    const auto path = target.substr(0, query_pos);
    const auto query = query_pos == std::string::npos ? std::string() : target.substr(query_pos + 1);

    if (method == "POST") {
        if (path.rfind("/api/review/", 0) == 0) {
            const auto id_text = path.substr(12);
            if (id_text.empty() || id_text.find_first_not_of("0123456789") != std::string::npos) {
                return HttpResponse{400, "application/json; charset=utf-8", "{\"error\":\"invalid sequence\"}"};
            }
            try {
                const auto sequence = static_cast<SequenceId>(std::stoul(id_text));
                return reviewDispositionResponse(sequence, body);
            } catch (const std::exception&) {
                return HttpResponse{400, "application/json; charset=utf-8", "{\"error\":\"invalid sequence\"}"};
            }
        }
        return HttpResponse{405, "application/json; charset=utf-8", "{\"error\":\"method not allowed\"}"};
    }
    if (method != "GET") {
        return HttpResponse{405, "application/json; charset=utf-8", "{\"error\":\"method not allowed\"}"};
    }

    if (path == "/api/health") {
        return HttpResponse{200, "application/json; charset=utf-8",
                            "{\"ok\":true,\"plc_healthy\":" + std::string(pipeline_.plcHealthy() ? "true" : "false") + "}"};
    }
    if (path == "/metrics") return metricsResponse();
    if (path == "/api/status") return statusResponse();
    if (path == "/api/results") return resultsResponse(query);
    if (path == "/api/defects") return defectsResponse(query);
    if (path == "/api/review") return reviewResponse(query);
    if (path == "/api/mes/records") return mesResponse(query);
    if (path.rfind("/api/", 0) == 0) {
        return HttpResponse{404, "application/json; charset=utf-8", "{\"error\":\"unknown endpoint\"}"};
    }

    std::string relative = path == "/" ? "/index.html" : path;
    if (relative.find("..") != std::string::npos) {
        return HttpResponse{403, "text/plain; charset=utf-8", "Forbidden"};
    }
    std::ifstream input(static_root_ + relative, std::ios::binary);
    if (!input) {
        return HttpResponse{404, "text/plain; charset=utf-8", "Not found"};
    }
    std::ostringstream contents;
    contents << input.rdbuf();
    return HttpResponse{200, contentType(relative), contents.str()};
}

bool HttpServer::start() {
    listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd_ < 0) return false;

    int reuse = 1;
    ::setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

    sockaddr_in address = {};
    address.sin_family = AF_INET;
    address.sin_port = htons(port_);
    if (host_.empty() || host_ == "0.0.0.0") {
        address.sin_addr.s_addr = htonl(INADDR_ANY);
    } else if (::inet_pton(AF_INET, host_.c_str(), &address.sin_addr) != 1) {
        ::close(listen_fd_);
        listen_fd_ = -1;
        return false;
    }

    if (::bind(listen_fd_, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 ||
        ::listen(listen_fd_, 16) != 0) {
        ::close(listen_fd_);
        listen_fd_ = -1;
        return false;
    }

    running_.store(true);
    thread_ = std::thread(&HttpServer::serveLoop, this);
    EDGE_LOG_INFO("HTTP server listening on " << host_ << ":" << port_
                  << " static=" << static_root_);
    return true;
}

void HttpServer::serveLoop() {
    while (running_.load()) {
        const int client = ::accept(listen_fd_, nullptr, nullptr);
        if (client < 0) {
            if (!running_.load()) break;
            continue;
        }
#ifdef SO_NOSIGPIPE
        int nosigpipe = 1;
        ::setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &nosigpipe, sizeof(nosigpipe));
#endif
        const auto request = readRequest(client);
        std::string method = "GET";
        std::string target = "/";
        std::string body;
        const auto header_end = request.find("\r\n\r\n");
        const auto head = header_end == std::string::npos ? request : request.substr(0, header_end);
        if (header_end != std::string::npos) body = request.substr(header_end + 4);
        const auto line_end = head.find("\r\n");
        if (line_end != std::string::npos || !head.empty()) {
            std::istringstream first_line(line_end == std::string::npos ? head : head.substr(0, line_end));
            first_line >> method >> target;
        }
        const auto response = handle(method, target, body);
        std::ostringstream wire;
        wire << "HTTP/1.1 " << response.status << " " << reasonPhrase(response.status) << "\r\n"
             << "Content-Type: " << response.content_type << "\r\n"
             << "Content-Length: " << response.body.size() << "\r\n"
             << "Connection: close\r\n\r\n"
             << response.body;
        sendAll(client, wire.str());
        ::close(client);
    }
}

void HttpServer::stop() {
    if (!running_.exchange(false)) return;
    if (listen_fd_ >= 0) {
        ::shutdown(listen_fd_, SHUT_RDWR);
        ::close(listen_fd_);
        listen_fd_ = -1;
    }
    if (thread_.joinable()) thread_.join();
}

}  // namespace edge
