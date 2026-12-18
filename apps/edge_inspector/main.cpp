#include "Aggregator.hpp"
#include "Backends.hpp"
#include "Config.hpp"
#include "Logger.hpp"
#include "Pipeline.hpp"
#include "Preprocessor.hpp"

#include <exception>
#include <iostream>
#include <string>

namespace {

void printUsage() {
    std::cout << "Usage: edge_inspector [--config <path>] [--seconds <n>] [--once]\n"
              << "  --config   INI configuration file (default: configs/edge_node.example.ini)\n"
              << "  --seconds  run duration in seconds (overrides runtime.run_seconds)\n"
              << "  --once     inspect exactly one unit\n";
}

}  // namespace

int main(int argc, char** argv) {
    std::string config_path = "configs/edge_node.example.ini";
    std::uint32_t seconds = 0;
    bool once = false;

    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--help" || arg == "-h") {
            printUsage();
            return 0;
        }
        if (arg == "--config" && i + 1 < argc) {
            config_path = argv[++i];
        } else if (arg == "--seconds" && i + 1 < argc) {
            try {
                seconds = static_cast<std::uint32_t>(std::stoul(argv[++i]));
            } catch (const std::exception&) {
                std::cerr << "Invalid value for --seconds\n";
                return 2;
            }
        } else if (arg == "--once") {
            once = true;
        } else {
            std::cerr << "Unknown argument: " << arg << '\n';
            printUsage();
            return 2;
        }
    }

    edge::EdgeConfig config = edge::EdgeConfig::defaults();
    std::string error;
    if (!config.loadFile(config_path, error)) {
        std::cerr << "Configuration error: " << error << '\n';
        return 2;
    }
    if (seconds != 0) config.runtime.run_seconds = seconds;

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
                                preprocessor, aggregator, options);
        if (!pipeline.initialize()) return 3;

        if (once) {
            pipeline.runUnits(1);
        } else {
            pipeline.runFor(config.runtime.run_seconds);
        }
        pipeline.stop();

        std::uint32_t pass = 0;
        std::uint32_t fail = 0;
        for (const auto& result : pipeline.results()) {
            if (result.decision == edge::Decision::Pass) ++pass;
            if (result.decision == edge::Decision::Fail) ++fail;
        }

        std::cout << "units=" << pipeline.results().size()
                  << " pass=" << pass
                  << " fail=" << fail
                  << " unknown=" << pipeline.unknownCount()
                  << " journal=" << config.runtime.journal_path << '\n';
        return 0;
    } catch (const std::exception& exception) {
        std::cerr << "Fatal: " << exception.what() << '\n';
        return 4;
    }
}
