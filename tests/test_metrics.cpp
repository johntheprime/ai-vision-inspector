#include "Aggregator.hpp"
#include "FileJournal.hpp"
#include "HttpServer.hpp"
#include "LoggingUplink.hpp"
#include "Pipeline.hpp"
#include "Preprocessor.hpp"
#include "SimCamera.hpp"
#include "SimInference.hpp"
#include "SimPlc.hpp"
#include "test_support.hpp"

#include <chrono>
#include <string>
#include <thread>

using namespace edge;
using namespace std::chrono_literals;

int main() {
    {
        // Shadow pipeline: PASS units are counted while shadow_mode stays 1.
        SimCamera camera(320, 240, 0.0);
        SimInference inference(3);
        EDGE_CHECK(inference.load("model", 3));
        SimPlc plc(500);
        FileJournal journal("test_metrics_shadow.jsonl");
        EDGE_CHECK(journal.open());
        LoggingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 3);
        PipelineOptions options{500, 10, true, true};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        EDGE_CHECK(pipeline.initialize());
        pipeline.runUnits(3);
        pipeline.stop();

        const auto stats = pipeline.stats();
        EDGE_CHECK(stats.total == 3);
        EDGE_CHECK(stats.pass == 3);
        EDGE_CHECK(stats.latency_count == 3);
        EDGE_CHECK(stats.latency_buckets.back() == 3);
        EDGE_CHECK(pipeline.modelVersion() == 3);
        EDGE_CHECK(pipeline.unitsPerMinute() == 3.0);

        HttpServer server(pipeline, "127.0.0.1", 18084, "frontend/dist", "cam", "inf", "plc");
        const auto metrics = server.handle("GET", "/metrics");
        EDGE_CHECK(metrics.status == 200);
        EDGE_CHECK(metrics.content_type.find("text/plain") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_units_total{decision=\"PASS\"} 3") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_shadow_mode 1") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_plc_healthy 1") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_model_version_info{version=\"3\"} 1") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_decision_latency_seconds_bucket{le=\"+Inf\"} 3") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_decision_latency_seconds_count 3") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_units_per_minute 3") != std::string::npos);
    }

    {
        // Online pipeline with a stale PLC heartbeat: UNKNOWN and plc_errors increment.
        SimCamera camera(320, 240, 0.0);
        SimInference inference(3);
        EDGE_CHECK(inference.load("model", 3));
        SimPlc plc(500);
        FileJournal journal("test_metrics_online.jsonl");
        EDGE_CHECK(journal.open());
        LoggingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 3);
        PipelineOptions options{500, 10, true, false};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        EDGE_CHECK(pipeline.initialize());
        plc.setHealthy(false);
        std::this_thread::sleep_for(40ms);
        pipeline.runUnits(1);
        pipeline.stop();

        const auto stats = pipeline.stats();
        EDGE_CHECK(stats.total == 1);
        EDGE_CHECK(stats.unknown == 1);
        EDGE_CHECK(stats.plc_errors == 1);

        HttpServer server(pipeline, "127.0.0.1", 18085, "frontend/dist", "cam", "inf", "plc");
        const auto metrics = server.handle("GET", "/metrics");
        EDGE_CHECK(metrics.status == 200);
        EDGE_CHECK(metrics.body.find("edge_units_total{decision=\"UNKNOWN\"} 1") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_shadow_mode 0") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_plc_healthy 0") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_plc_errors_total 1") != std::string::npos);
    }

    return edge::test::report("test_metrics");
}
