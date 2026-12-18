#include "Aggregator.hpp"
#include "FileJournal.hpp"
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

namespace {

class CountingUplink final : public IUplink {
public:
    bool publish(const UnitResult&) override { ++count_; return true; }
    std::string name() const override { return "CountingUplink"; }
    std::uint32_t count() const { return count_; }

private:
    std::uint32_t count_{0};
};

}  // namespace

int main() {
    {
        SimCamera camera(320, 240, 0.0);
        SimInference inference(1);
        EDGE_CHECK(inference.load("model", 1));
        SimPlc plc(500);
        FileJournal journal("test_pipeline_clean.jsonl");
        EDGE_CHECK(journal.open());
        CountingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
        PipelineOptions options{500, 10, true};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        EDGE_CHECK(pipeline.initialize());
        pipeline.runUnits(4);
        pipeline.stop();

        EDGE_CHECK(pipeline.results().size() == 4);
        EDGE_CHECK(pipeline.unknownCount() == 0);
        for (const auto& result : pipeline.results()) {
            EDGE_CHECK(result.decision == Decision::Pass);
            EDGE_CHECK(result.published_to_plc);
        }
        EDGE_CHECK(plc.writes().size() == 4);
        EDGE_CHECK(uplink.count() == 4);
    }

    {
        SimCamera camera(320, 240, 1.0);
        SimInference inference(1);
        EDGE_CHECK(inference.load("model", 1));
        SimPlc plc(500);
        FileJournal journal("test_pipeline_defective.jsonl");
        EDGE_CHECK(journal.open());
        CountingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
        PipelineOptions options{500, 10, true};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        EDGE_CHECK(pipeline.initialize());
        pipeline.runUnits(4);
        pipeline.stop();

        EDGE_CHECK(pipeline.results().size() == 4);
        EDGE_CHECK(pipeline.unknownCount() == 0);
        for (const auto& result : pipeline.results()) {
            EDGE_CHECK(result.decision == Decision::Fail);
        }
    }

    {
        SimCamera camera(320, 240, 0.0);
        SimInference inference(1);
        EDGE_CHECK(inference.load("model", 1));
        SimPlc plc(500);
        FileJournal journal("test_pipeline_fault.jsonl");
        EDGE_CHECK(journal.open());
        CountingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
        PipelineOptions options{500, 10, true};

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        EDGE_CHECK(pipeline.initialize());
        plc.setHealthy(false);
        std::this_thread::sleep_for(40ms);
        pipeline.runUnits(3);
        pipeline.stop();

        EDGE_CHECK(pipeline.results().size() == 3);
        EDGE_CHECK(pipeline.unknownCount() == 3);
        EDGE_CHECK(!pipeline.plcHealthy());
        for (const auto& result : pipeline.results()) {
            EDGE_CHECK(result.decision == Decision::Unknown);
        }
    }

    {
        // Shadow mode: decide and record every unit, never write the PLC.
        SimCamera camera(320, 240, 1.0);
        SimInference inference(1);
        EDGE_CHECK(inference.load("model", 1));
        SimPlc plc(500);
        FileJournal journal("test_pipeline_shadow.jsonl");
        EDGE_CHECK(journal.open());
        CountingUplink uplink;
        Preprocessor preprocessor(96, 80);
        Aggregator aggregator(Thresholds{0.55f, 0.55f, 0.65f}, 3, 1);
        PipelineOptions options{500, 10, true, true};
        EDGE_CHECK(options.shadow_mode);

        Pipeline pipeline(camera, inference, plc, journal, uplink, preprocessor, aggregator, options);
        EDGE_CHECK(pipeline.initialize());
        EDGE_CHECK(pipeline.shadowMode());
        pipeline.runUnits(3);
        pipeline.stop();

        EDGE_CHECK(pipeline.results().size() == 3);
        EDGE_CHECK(pipeline.unknownCount() == 0);
        for (const auto& result : pipeline.results()) {
            EDGE_CHECK(result.decision == Decision::Fail);
            EDGE_CHECK(result.shadow);
            EDGE_CHECK(!result.published_to_plc);
        }
        EDGE_CHECK(plc.writes().empty());
        EDGE_CHECK(uplink.count() == 3);
    }

    return edge::test::report("test_pipeline");
}
