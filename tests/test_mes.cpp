#include "Aggregator.hpp"
#include "FileJournal.hpp"
#include "HttpServer.hpp"
#include "LoggingUplink.hpp"
#include "MesOutbox.hpp"
#include "Pipeline.hpp"
#include "Preprocessor.hpp"
#include "ReviewQueue.hpp"
#include "SimCamera.hpp"
#include "SimInference.hpp"
#include "SimPlc.hpp"
#include "test_support.hpp"

#include <cstdio>
#include <string>

using namespace edge;

int main() {
    {
        const std::string path = "test_mes_outbox.jsonl";
        std::remove(path.c_str());
        MesOutbox outbox(path, "LINE-07");
        EDGE_CHECK(outbox.open());

        UnitResult result;
        result.sequence = 11;
        result.camera_id = "CAM-2";
        result.decision = Decision::Fail;
        result.confidence = 0.75f;
        result.model_version = 4;
        result.timestamp_ns = nowNs();
        result.thresholds = Thresholds{0.5f, 0.6f, 0.7f};
        result.reason = "contamination 0.9 > 0.5";
        result.shadow = true;
        DefectDetail detail;
        detail.type = "contamination";
        detail.score = 0.9f;
        detail.threshold = 0.5f;
        detail.tile_index = 2;
        detail.tile_rect = Rect{10, 20, 30, 40};
        detail.reason = "contamination at tile 2";
        result.defect_details.push_back(detail);
        outbox.append(result);

        UnitResult pass;
        pass.sequence = 12;
        pass.camera_id = "CAM-2";
        pass.decision = Decision::Pass;
        pass.model_version = 4;
        pass.timestamp_ns = nowNs();
        outbox.append(pass);
        EDGE_CHECK(outbox.count() == 2);

        ReviewItem reviewed;
        reviewed.sequence = 11;
        reviewed.model_decision = Decision::Fail;
        reviewed.disposition = "PASS";
        reviewed.operator_id = "alice";
        reviewed.review_reason = "manual recheck";
        reviewed.meaning = "human disposition";
        reviewed.signature = "abc123";
        reviewed.reviewed_at_ns = nowNs();
        outbox.appendReview(reviewed);
        EDGE_CHECK(outbox.count() == 3);
        outbox.close();

        const auto first = outbox.readFrom(0, 1);
        EDGE_CHECK(first.total == 3);
        EDGE_CHECK(first.records.size() == 1);
        EDGE_CHECK(first.records[0].find("\"record_type\":\"inspection\"") != std::string::npos);
        EDGE_CHECK(first.records[0].find("\"schema\":\"ebr.inspection.v1\"") != std::string::npos);
        EDGE_CHECK(first.records[0].find("\"line_id\":\"LINE-07\"") != std::string::npos);
        EDGE_CHECK(first.records[0].find("\"thresholds\":{\"contamination\":0.5,\"flaw\":0.6,\"anomaly\":0.7}") != std::string::npos);
        EDGE_CHECK(first.records[0].find("\"type\":\"contamination\"") != std::string::npos);
        EDGE_CHECK(first.records[0].find("\"shadow\":true") != std::string::npos);

        const auto rest = outbox.readFrom(1, 10);
        EDGE_CHECK(rest.records.size() == 2);
        EDGE_CHECK(rest.records[1].find("\"record_type\":\"review\"") != std::string::npos);
        EDGE_CHECK(rest.records[1].find("\"disposition\":\"PASS\"") != std::string::npos);
        EDGE_CHECK(rest.records[1].find("\"operator\":\"alice\"") != std::string::npos);
    }

    {
        const std::string review_path = "test_mes_review.jsonl";
        const std::string mes_path = "test_mes_http.jsonl";
        std::remove(review_path.c_str());
        std::remove(mes_path.c_str());
        ReviewQueue review(review_path, "mes-test-key");
        EDGE_CHECK(review.open());
        MesOutbox mes(mes_path, "LINE-09");
        EDGE_CHECK(mes.open());

        SimCamera camera(320, 240, 1.0);
        SimInference inference(1);
        EDGE_CHECK(inference.load("model", 1));
        SimPlc plc(500);
        FileJournal journal("test_mes_http_journal.jsonl");
        EDGE_CHECK(journal.open());
        LoggingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
        PipelineOptions options{500, 10, true, true};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        pipeline.setResultSink([&review, &mes](const UnitResult& result) {
            review.observe(result);
            mes.append(result);
        });
        EDGE_CHECK(pipeline.initialize());
        pipeline.runUnits(2);
        pipeline.stop();

        EDGE_CHECK(mes.count() == 2);
        HttpServer server(pipeline, "127.0.0.1", 18083, "frontend/dist", "cam", "inf", "plc",
                          &review, &mes);

        const auto page = server.handle("GET", "/api/mes/records?since=0&limit=10");
        EDGE_CHECK(page.status == 200);
        EDGE_CHECK(page.body.find("\"schema\":\"ebr.inspection.v1\"") != std::string::npos);
        EDGE_CHECK(page.body.find("\"line_id\":\"LINE-09\"") != std::string::npos);
        EDGE_CHECK(page.body.find("\"total\":2") != std::string::npos);
        EDGE_CHECK(page.body.find("\"next_since\":2") != std::string::npos);
        EDGE_CHECK(page.body.find("\"record_type\":\"inspection\"") != std::string::npos);
        EDGE_CHECK(page.body.find("\"sequence\":1") != std::string::npos);

        const std::string body = "{\"disposition\":\"FAIL\",\"operator\":\"bob\",\"reason\":\"visible residue\"}";
        const auto posted = server.handle("POST", "/api/review/1", body);
        EDGE_CHECK(posted.status == 200);
        EDGE_CHECK(mes.count() == 3);

        const auto after = server.handle("GET", "/api/mes/records?since=2&limit=10");
        EDGE_CHECK(after.status == 200);
        EDGE_CHECK(after.body.find("\"total\":3") != std::string::npos);
        EDGE_CHECK(after.body.find("\"record_type\":\"review\"") != std::string::npos);
        EDGE_CHECK(after.body.find("\"disposition\":\"FAIL\"") != std::string::npos);
        EDGE_CHECK(after.body.find("\"operator\":\"bob\"") != std::string::npos);
        EDGE_CHECK(after.body.find("\"next_since\":3") != std::string::npos);
        EDGE_CHECK(server.handle("GET", "/api/mes/records?since=abc").status == 400);
    }

    return edge::test::report("test_mes");
}
