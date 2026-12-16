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
    result.decision = Decision::Fail;
    result.confidence = 0.8f;
    result.model_version = 3;
    result.timestamp_ns = nowNs();
    result.reason = "contamination detected";
    result.published_to_plc = true;

    EDGE_CHECK(journal.append(result));
    journal.close();

    std::ifstream input(path);
    std::stringstream buffer;
    buffer << input.rdbuf();
    const std::string text = buffer.str();

    EDGE_CHECK(text.find("\"sequence\":42") != std::string::npos);
    EDGE_CHECK(text.find("\"decision\":\"FAIL\"") != std::string::npos);
    EDGE_CHECK(text.find("\"model_version\":3") != std::string::npos);
    EDGE_CHECK(text.find("\"checksum\"") != std::string::npos);

    return edge::test::report("test_journal");
}
