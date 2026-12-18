#include "FileJournal.hpp"
#include "test_support.hpp"

#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>

using namespace edge;

int main() {
    const std::string path = "test_journal_fixture.jsonl";
    std::remove(path.c_str());

    FileJournal journal(path);
    EDGE_CHECK(journal.open());

    UnitResult result;
    result.sequence = 42;
    result.camera_id = "CAM-07";
    result.decision = Decision::Fail;
    result.confidence = 0.8f;
    result.model_version = 3;
    result.timestamp_ns = nowNs();
    result.reason = "contamination detected";
    DefectDetail detail;
    detail.type = "contamination";
    detail.score = 0.91f;
    detail.threshold = 0.55f;
    detail.tile_index = 2;
    detail.reason = "contamination at tile 2";
    result.defect_details.push_back(detail);
    result.published_to_plc = true;
    result.shadow = true;

    EDGE_CHECK(journal.append(result));
    journal.close();

    std::ifstream input(path);
    std::stringstream buffer;
    buffer << input.rdbuf();
    const std::string text = buffer.str();

    EDGE_CHECK(text.find("\"sequence\":42") != std::string::npos);
    EDGE_CHECK(text.find("\"decision\":\"FAIL\"") != std::string::npos);
    EDGE_CHECK(text.find("\"camera\":\"CAM-07\"") != std::string::npos);
    EDGE_CHECK(text.find("\"model_version\":3") != std::string::npos);
    EDGE_CHECK(text.find("\"defects\":[{\"type\":\"contamination\"") != std::string::npos);
    EDGE_CHECK(text.find("\"shadow\":true") != std::string::npos);
    EDGE_CHECK(text.find("\"thresholds\":{") != std::string::npos);
    EDGE_CHECK(text.find("\"checksum\"") != std::string::npos);

    return edge::test::report("test_journal");
}
