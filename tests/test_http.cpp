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

using namespace edge;

int main() {
    SimCamera camera(320, 240, 0.0);
    SimInference inference(1);
    EDGE_CHECK(inference.load("model", 1));
    SimPlc plc(500);
    FileJournal journal("test_http_journal.jsonl");
    EDGE_CHECK(journal.open());
    LoggingUplink uplink;
    Preprocessor preprocessor(96, 80);
    Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
    PipelineOptions options{500, 10, true};

    Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
    EDGE_CHECK(pipeline.initialize());
    pipeline.runUnits(3);
    pipeline.stop();

    HttpServer server(pipeline, "127.0.0.1", 18081, "frontend/dist", "cam", "inf", "plc");

    const auto health = server.handle("GET", "/api/health");
    EDGE_CHECK(health.status == 200);
    EDGE_CHECK(health.body.find("\"ok\":true") != std::string::npos);

    const auto status = server.handle("GET", "/api/status");
    EDGE_CHECK(status.status == 200);
    EDGE_CHECK(status.body.find("\"total\":3") != std::string::npos);
    EDGE_CHECK(status.body.find("\"camera\":\"cam\"") != std::string::npos);
    EDGE_CHECK(status.body.find("\"last_decision\":\"PASS\"") != std::string::npos);
    EDGE_CHECK(status.body.find("\"shadow_mode\":false") != std::string::npos);

    const auto results = server.handle("GET", "/api/results?limit=2");
    EDGE_CHECK(results.status == 200);
    EDGE_CHECK(results.body.front() == '[');
    EDGE_CHECK(results.body.find("\"sequence\":3") != std::string::npos);
    EDGE_CHECK(results.body.find("\"camera\":\"SIM-CAM-01\"") != std::string::npos);
    EDGE_CHECK(results.body.find("\"defects\":[") != std::string::npos);
    EDGE_CHECK(results.body.find("\"shadow\":false") != std::string::npos);

    const auto defects = server.handle("GET", "/api/defects?limit=5");
    EDGE_CHECK(defects.status == 200);
    EDGE_CHECK(defects.body.front() == '[');

    EDGE_CHECK(server.handle("GET", "/api/unknown").status == 404);
    EDGE_CHECK(server.handle("POST", "/api/status").status == 405);
    EDGE_CHECK(server.handle("GET", "/../secrets").status == 403);

    return edge::test::report("test_http");
}
