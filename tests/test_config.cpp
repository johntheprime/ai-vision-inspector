#include "Config.hpp"
#include "test_support.hpp"

#include <fstream>

using namespace edge;

int main() {
    const std::string path = "test_config_fixture.ini";
    {
        std::ofstream output(path);
        output << "[camera]\n"
               << "backend=sim\n"
               << "width=800\n"
               << "height=600\n"
               << "defect_rate=0.4\n"
               << "[inference]\n"
               << "backend=sim\n"
               << "model_version=7\n"
               << "[plc]\n"
               << "backend=modbus\n"
               << "register_base=100\n"
               << "response_timeout_ms=75\n"
               << "retries=3\n"
               << "[decision]\n"
               << "threshold_contamination=0.42\n"
               << "fail_closed=false\n"
               << "shadow_mode=true\n"
               << "[runtime]\n"
               << "run_seconds=2\n";
    }

    EdgeConfig config;
    std::string error;
    EDGE_CHECK(config.loadFile(path, error));
    EDGE_CHECK(error.empty());
    EDGE_CHECK(config.camera.width == 800);
    EDGE_CHECK(config.camera.height == 600);
    EDGE_CHECK(config.inference.model_version == 7);
    EDGE_CHECK(config.plc.backend == "modbus");
    EDGE_CHECK(config.plc.register_base == 100);
    EDGE_CHECK(config.plc.response_timeout_ms == 75);
    EDGE_CHECK(config.plc.retries == 3);
    EDGE_CHECK(config.decision.thresholds.contamination == 0.42f);
    EDGE_CHECK(config.decision.fail_closed == false);
    EDGE_CHECK(config.decision.shadow_mode == true);
    EDGE_CHECK(config.runtime.run_seconds == 2);

    EdgeConfig missing;
    std::string missing_error;
    EDGE_CHECK(!missing.loadFile("does_not_exist.ini", missing_error));
    EDGE_CHECK(!missing_error.empty());

    const std::string bad_path = "test_config_bad.ini";
    {
        std::ofstream output(bad_path);
        output << "[camera]\nwidth=abc\n";
    }
    EdgeConfig bad;
    std::string bad_error;
    EDGE_CHECK(!bad.loadFile(bad_path, bad_error));
    EDGE_CHECK(bad_error.find("camera.width") != std::string::npos);

    return edge::test::report("test_config");
}
