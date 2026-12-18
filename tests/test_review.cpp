#include "Aggregator.hpp"
#include "FileJournal.hpp"
#include "HttpServer.hpp"
#include "LoggingUplink.hpp"
#include "Pipeline.hpp"
#include "Preprocessor.hpp"
#include "ReviewQueue.hpp"
#include "Sha256.hpp"
#include "SimCamera.hpp"
#include "SimInference.hpp"
#include "SimPlc.hpp"
#include "test_support.hpp"

#include <cstdio>
#include <string>

using namespace edge;

int main() {
    // Cryptographic primitives: FIPS 180-4 and RFC 4231 vectors.
    EDGE_CHECK(sha256Hex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    EDGE_CHECK(hmacSha256Hex("Jefe", "what do ya want for nothing?") ==
               "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");

    const std::string queue_path = "test_review_queue.jsonl";
    std::remove(queue_path.c_str());
    {
        ReviewQueue queue(queue_path, "unit-test-key");
        EDGE_CHECK(queue.open());

        UnitResult shadow;
        shadow.sequence = 1;
        shadow.camera_id = "CAM-A";
        shadow.decision = Decision::Fail;
        shadow.confidence = 0.9f;
        shadow.model_version = 2;
        shadow.timestamp_ns = nowNs();
        shadow.reason = "contamination 0.9 > 0.55";
        shadow.shadow = true;
        DefectDetail detail;
        detail.type = "contamination";
        detail.score = 0.9f;
        detail.threshold = 0.55f;
        shadow.defect_details.push_back(detail);
        queue.observe(shadow);

        UnitResult unknown;
        unknown.sequence = 2;
        unknown.camera_id = "CAM-A";
        unknown.decision = Decision::Unknown;
        unknown.model_version = 2;
        unknown.timestamp_ns = nowNs();
        unknown.reason = "camera timeout";
        queue.observe(unknown);

        EDGE_CHECK(queue.pendingCount() == 2);
        EDGE_CHECK(queue.reviewedCount() == 0);

        ReviewRequest bad;
        bad.disposition = "MAYBE";
        bad.operator_id = "alice";
        bad.reason = "nope";
        std::string error;
        EDGE_CHECK(!queue.disposition(1, bad, error));
        EDGE_CHECK(error.find("PASS or FAIL") != std::string::npos);

        ReviewRequest missing_operator;
        missing_operator.disposition = "PASS";
        missing_operator.reason = "looks fine";
        EDGE_CHECK(!queue.disposition(1, missing_operator, error));

        ReviewRequest request;
        request.disposition = "PASS";
        request.operator_id = "alice";
        request.reason = "manual check, no visible contamination";
        request.meaning = "human disposition of shadow unit";
        ReviewItem reviewed;
        EDGE_CHECK(queue.disposition(1, request, error, &reviewed));
        EDGE_CHECK(reviewed.status == "reviewed");
        EDGE_CHECK(reviewed.disposition == "PASS");
        EDGE_CHECK(reviewed.operator_id == "alice");
        EDGE_CHECK(reviewed.signature.size() == 64);
        EDGE_CHECK(queue.verify(reviewed));

        ReviewItem tampered = reviewed;
        tampered.disposition = "FAIL";
        EDGE_CHECK(!queue.verify(tampered));

        EDGE_CHECK(!queue.disposition(1, request, error));
        EDGE_CHECK(error.find("already reviewed") != std::string::npos);
        EDGE_CHECK(!queue.disposition(99, request, error));
        EDGE_CHECK(error.find("not found") != std::string::npos);
        EDGE_CHECK(queue.pendingCount() == 1);
        EDGE_CHECK(queue.reviewedCount() == 1);
        queue.close();
    }

    {
        // Reload from the append-only file: state and signatures survive restart.
        ReviewQueue queue(queue_path, "unit-test-key");
        EDGE_CHECK(queue.open());
        EDGE_CHECK(queue.all().size() == 2);
        const auto first = queue.find(1);
        EDGE_CHECK(first.has_value());
        EDGE_CHECK(first->status == "reviewed");
        EDGE_CHECK(first->disposition == "PASS");
        EDGE_CHECK(first->operator_id == "alice");
        EDGE_CHECK(queue.verify(*first));
        const auto second = queue.find(2);
        EDGE_CHECK(second.has_value());
        EDGE_CHECK(second->status == "pending");
        EDGE_CHECK(second->model_decision == Decision::Unknown);
        EDGE_CHECK(second->reason == "camera timeout");
        queue.close();
    }

    {
        // HTTP API: queue listing, signed disposition, errors, metrics, status.
        const std::string review_path = "test_review_http.jsonl";
        std::remove(review_path.c_str());
        ReviewQueue review(review_path, "http-test-key");
        EDGE_CHECK(review.open());

        SimCamera camera(320, 240, 1.0);
        SimInference inference(1);
        EDGE_CHECK(inference.load("model", 1));
        SimPlc plc(500);
        FileJournal journal("test_review_http_journal.jsonl");
        EDGE_CHECK(journal.open());
        LoggingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
        PipelineOptions options{500, 10, true, true};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        pipeline.setResultSink([&review](const UnitResult& result) { review.observe(result); });
        EDGE_CHECK(pipeline.initialize());
        pipeline.runUnits(3);
        pipeline.stop();

        EDGE_CHECK(review.pendingCount() == 3);
        HttpServer server(pipeline, "127.0.0.1", 18082, "frontend/dist", "cam", "inf", "plc", &review);

        const auto pending = server.handle("GET", "/api/review");
        EDGE_CHECK(pending.status == 200);
        EDGE_CHECK(pending.body.front() == '[');
        EDGE_CHECK(pending.body.find("\"sequence\":1") != std::string::npos);
        EDGE_CHECK(pending.body.find("\"status\":\"pending\"") != std::string::npos);
        EDGE_CHECK(pending.body.find("\"shadow\":true") != std::string::npos);
        EDGE_CHECK(pending.body.find("\"type\":\"contamination\"") != std::string::npos);

        const auto status_before = server.handle("GET", "/api/status");
        EDGE_CHECK(status_before.body.find("\"review_pending\":3") != std::string::npos);

        const std::string body =
            "{\"disposition\":\"PASS\",\"operator\":\"alice\","
            "\"reason\":\"manual check after shadow run\",\"meaning\":\"human disposition\"}";
        const auto posted = server.handle("POST", "/api/review/1", body);
        EDGE_CHECK(posted.status == 200);
        EDGE_CHECK(posted.body.find("\"status\":\"reviewed\"") != std::string::npos);
        EDGE_CHECK(posted.body.find("\"disposition\":\"PASS\"") != std::string::npos);
        EDGE_CHECK(posted.body.find("\"operator\":\"alice\"") != std::string::npos);
        EDGE_CHECK(posted.body.find("\"signature_valid\":true") != std::string::npos);
        EDGE_CHECK(posted.body.find("\"signature\":\"") != std::string::npos);

        const auto pending_after = server.handle("GET", "/api/review?status=pending");
        EDGE_CHECK(pending_after.body.find("\"sequence\":1,") == std::string::npos);
        EDGE_CHECK(server.handle("GET", "/api/status").body.find("\"review_pending\":2") != std::string::npos);

        const auto all = server.handle("GET", "/api/review?status=all&limit=10");
        EDGE_CHECK(all.body.find("\"sequence\":1") != std::string::npos);
        EDGE_CHECK(all.body.find("\"sequence\":3") != std::string::npos);

        EDGE_CHECK(server.handle("POST", "/api/review/1", body).status == 409);
        EDGE_CHECK(server.handle("POST", "/api/review/99", body).status == 404);
        EDGE_CHECK(server.handle("POST", "/api/review/2",
                                 "{\"disposition\":\"MAYBE\",\"operator\":\"a\",\"reason\":\"b\"}").status == 400);
        EDGE_CHECK(server.handle("POST", "/api/review/2",
                                 "{\"disposition\":\"FAIL\",\"operator\":\"\",\"reason\":\"b\"}").status == 400);
        EDGE_CHECK(server.handle("POST", "/api/review/abc", body).status == 400);
        EDGE_CHECK(server.handle("POST", "/api/status", body).status == 405);

        const auto metrics = server.handle("GET", "/metrics");
        EDGE_CHECK(metrics.body.find("edge_review_pending 2") != std::string::npos);
        EDGE_CHECK(metrics.body.find("edge_review_reviewed_total 1") != std::string::npos);
    }

    return edge::test::report("test_review");
}
