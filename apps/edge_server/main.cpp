#include "Aggregator.hpp"
#include "Backends.hpp"
#include "Config.hpp"
#include "HttpServer.hpp"
#include "Logger.hpp"
#include "MesOutbox.hpp"
#include "Pipeline.hpp"
#include "Preprocessor.hpp"
#include "ReviewQueue.hpp"

#include <atomic>
#include <chrono>
#include <csignal>
#include <exception>
#include <iostream>
#include <memory>
#include <string>
#include <thread>

namespace {

std::atomic<bool> g_stop{false};

void onSignal(int) {
    g_stop.store(true);
}

}  // namespace

int main(int argc, char** argv) {
    std::string config_path = "configs/edge_node.example.ini";
    std::uint16_t port_override = 0;

    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--config" && i + 1 < argc) {
            config_path = argv[++i];
        } else if (arg == "--port" && i + 1 < argc) {
            try {
                port_override = static_cast<std::uint16_t>(std::stoul(argv[++i]));
            } catch (const std::exception&) {
                std::cerr << "invalid --port value\n";
                return 2;
            }
        } else if (arg == "--help" || arg == "-h") {
            std::cout << "Usage: edge_server [--config <path>] [--port <n>]\n";
            return 0;
        } else {
            std::cerr << "Unknown argument: " << arg << '\n';
            return 2;
        }
    }

    edge::EdgeConfig config = edge::EdgeConfig::defaults();
    std::string error;
    if (!config.loadFile(config_path, error)) {
        std::cerr << "Configuration error: " << error << '\n';
        return 2;
    }
    if (port_override != 0) config.server.port = port_override;

    try {
        auto camera = edge::makeCamera(config.camera);
        auto inference = edge::makeInference(config.inference);
        auto plc = edge::makePlc(config.plc);
        auto journal = edge::makeJournal(config);
        auto uplink = edge::makeUplink();

        edge::Preprocessor preprocessor(config.preprocess.tile_size, config.preprocess.stride);
        edge::Aggregator aggregator(config.decision.thresholds, config.decision.top_k,
                                    inference->modelVersion());

        edge::PipelineOptions options;
        options.decision_timeout_ms = config.plc.decision_timeout_ms;
        options.heartbeat_interval_ms = config.plc.heartbeat_interval_ms;
        options.fail_closed = config.decision.fail_closed;
        options.shadow_mode = config.decision.shadow_mode;

        edge::Pipeline pipeline(*camera, *inference, *plc, *journal, *uplink,
                                preprocessor, aggregator, options, config.server.recent_limit);
        if (!pipeline.initialize()) return 3;

        std::unique_ptr<edge::ReviewQueue> review;
        if (config.review.enabled) {
            review = std::make_unique<edge::ReviewQueue>(config.review.path, config.review.signing_key);
            if (!review->open()) {
                std::cerr << "Cannot open review queue: " << config.review.path << '\n';
                return 6;
            }
        }
        std::unique_ptr<edge::MesOutbox> mes;
        if (config.mes.enabled) {
            mes = std::make_unique<edge::MesOutbox>(config.mes.path, config.mes.line_id);
            if (!mes->open()) {
                std::cerr << "Cannot open MES outbox: " << config.mes.path << '\n';
                return 6;
            }
        }
        auto* review_ptr = review.get();
        auto* mes_ptr = mes.get();
        pipeline.setResultSink([review_ptr, mes_ptr](const edge::UnitResult& result) {
            if (review_ptr) review_ptr->observe(result);
            if (mes_ptr) mes_ptr->append(result);
        });

        edge::HttpServer server(pipeline, config.server.host, config.server.port,
                                config.server.static_root,
                                camera->name(), inference->name(), plc->name(),
                                review.get(), mes.get());
        if (!server.start()) return 5;

        std::signal(SIGINT, onSignal);
        std::signal(SIGTERM, onSignal);

        std::thread worker([&pipeline]() { pipeline.runForever(); });

        std::cout << "edge service listening on http://" << config.server.host << ':'
                  << config.server.port << " (Ctrl+C to stop)\n";

        while (!g_stop.load()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
        }

        server.stop();
        pipeline.stop();
        if (worker.joinable()) worker.join();

        const auto stats = pipeline.stats();
        std::cout << "stopped: total=" << stats.total << " pass=" << stats.pass
                  << " fail=" << stats.fail << " unknown=" << stats.unknown << '\n';
        return 0;
    } catch (const std::exception& exception) {
        std::cerr << "Fatal: " << exception.what() << '\n';
        return 4;
    }
}
