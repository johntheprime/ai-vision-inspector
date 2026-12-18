#pragma once

#include "Types.hpp"

#include <cstddef>
#include <cstdint>
#include <string>

namespace edge {

struct EdgeConfig {
    struct Camera {
        std::string backend{"sim"};
        std::uint32_t width{640};
        std::uint32_t height{480};
        double defect_rate{0.25};
        std::uint32_t device_index{0};
        std::string trigger_mode{"hardware"};
        std::string trigger_source{"Line0"};
        std::uint32_t exposure_us{20000};
        std::uint32_t frame_timeout_ms{1000};
    } camera;

    struct Inference {
        std::string backend{"sim"};
        std::string model_path{"models/inspection.model"};
        std::uint32_t model_version{1};
        std::string input_name{"image"};
        std::uint32_t gpu_memory_mb{512};
        std::uint32_t tensorrt_workspace_mb{1024};
        std::uint32_t batch_size{16};
        bool use_tensorrt{true};
    } inference;

    struct Plc {
        std::string backend{"sim"};
        std::string host{"127.0.0.1"};
        std::uint16_t port{502};
        std::uint16_t unit_id{1};
        std::uint16_t register_base{0};
        std::uint32_t decision_timeout_ms{500};
        std::uint32_t response_timeout_ms{100};
        std::uint32_t retries{1};
        std::uint32_t heartbeat_interval_ms{500};
        std::uint32_t stale_timeout_ms{2000};
    } plc;

    struct Preprocess {
        std::uint32_t tile_size{224};
        std::uint32_t stride{190};
    } preprocess;

    struct Decision {
        Thresholds thresholds;
        std::uint32_t top_k{3};
        bool fail_closed{true};
        // Shadow mode decides and journals every unit but never commands the
        // PLC reject; required until the locked test set and shadow gate pass.
        bool shadow_mode{false};
    } decision;

    struct Runtime {
        std::uint32_t max_pending{8};
        std::uint32_t run_seconds{5};
        std::string journal_path{"journal.jsonl"};
    } runtime;

    struct Database {
        std::string backend{"file"};
        std::string conninfo{"host=127.0.0.1 port=5432 dbname=edge_ai user=edge password=edge"};
    } database;

    struct Server {
        std::string host{"0.0.0.0"};
        std::uint16_t port{8080};
        std::string static_root{"frontend/dist"};
        std::size_t recent_limit{200};
    } server;

    struct Review {
        bool enabled{true};
        std::string path{"review.jsonl"};
        // HMAC-SHA256 key for human disposition e-signatures. Change in production.
        std::string signing_key{"edge-review-local-key"};
    } review;

    struct Mes {
        bool enabled{true};
        std::string path{"mes_outbox.jsonl"};
        std::string line_id{"LINE-01"};
    } mes;

    static EdgeConfig defaults();
    bool loadFile(const std::string& path, std::string& error);
};

}  // namespace edge
