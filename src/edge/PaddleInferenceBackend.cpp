#include "PaddleBackend.hpp"
#include "Logger.hpp"

#include <paddle_inference_api.h>

#include <algorithm>
#include <cstddef>
#include <string>
#include <vector>

namespace edge {
namespace {

class PaddleInference final : public IInference {
public:
    explicit PaddleInference(const EdgeConfig::Inference& config) : config_(config) {}

    bool load(const std::string&, std::uint32_t version) override {
        paddle::AnalysisConfig config;
        config.SetModel(config_.model_path + "/model.pdmodel",
                        config_.model_path + "/model.pdiparams");

        const auto gpu_memory = config_.gpu_memory_mb == 0 ? 512U : config_.gpu_memory_mb;
        config.EnableUseGpu(gpu_memory, 0);

        if (config_.use_tensorrt) {
            const auto batch = config_.batch_size == 0 ? 1U : config_.batch_size;
            const auto workspace = config_.tensorrt_workspace_mb == 0 ? 1024U : config_.tensorrt_workspace_mb;
            config.EnableTensorRtEngine(static_cast<int>(workspace),
                                        static_cast<int>(batch),
                                        3,
                                        paddle::AnalysisConfig::Precision::kFloat32,
                                        false,
                                        false);
        }
        config.EnableMemoryOptim();

        predictor_ = paddle::CreatePredictor(config);
        if (!predictor_) return false;

        const auto input_names = predictor_->GetInputNames();
        if (input_names.empty()) return false;
        input_name_ = config_.input_name.empty() ? input_names.front() : config_.input_name;
        version_ = version == 0 ? config_.model_version : version;
        loaded_ = true;

        EDGE_LOG_INFO("Paddle Inference predictor loaded from " << config_.model_path
                      << " version=" << version_
                      << " tensorrt=" << (config_.use_tensorrt ? "on" : "off"));
        return true;
    }

    bool infer(const std::vector<Tile>& tiles, std::vector<TileScores>& out) override {
        if (!loaded_ || !predictor_) return false;
        out.clear();
        if (tiles.empty()) return true;

        const std::uint32_t height = tiles.front().height;
        const std::uint32_t width = tiles.front().width;
        if (height == 0 || width == 0) return false;
        const auto expected = static_cast<std::size_t>(height) * width;
        for (const auto& tile : tiles) {
            if (tile.height != height || tile.width != width || tile.data.size() != expected) return false;
        }

        const std::uint32_t batch_limit = config_.batch_size == 0 ? 1U : config_.batch_size;
        out.reserve(tiles.size());

        for (std::size_t offset = 0; offset < tiles.size(); offset += batch_limit) {
            const auto batch = static_cast<std::uint32_t>(
                std::min<std::size_t>(batch_limit, tiles.size() - offset));
            const auto pixels_per_tile = static_cast<std::size_t>(height) * width;

            auto* input = predictor_->GetInput(input_name_);
            if (!input) return false;
            input->Resize({static_cast<int>(batch), 1, static_cast<int>(height), static_cast<int>(width)});

            std::vector<float> pixels(static_cast<std::size_t>(batch) * pixels_per_tile);
            for (std::uint32_t b = 0; b < batch; ++b) {
                const auto& tile = tiles[offset + b];
                for (std::size_t p = 0; p < pixels_per_tile; ++p) {
                    pixels[static_cast<std::size_t>(b) * pixels_per_tile + p] =
                        static_cast<float>(tile.data[p]) / 255.0f;
                }
            }
            input->CopyFromCpu(pixels.data());
            predictor_->Run();

            auto* output = predictor_->GetOutput(0);
            if (!output) return false;
            const auto value_count = static_cast<std::size_t>(output->shape().production());
            std::vector<float> values(value_count);
            output->CopyToCpu(values.data());

            const auto output_shape = output->shape();
            const std::size_t classes = output_shape.size() >= 2
                ? static_cast<std::size_t>(output_shape[1]) : 1;
            const std::size_t stride = std::max<std::size_t>(classes, 1);

            for (std::uint32_t b = 0; b < batch; ++b) {
                const std::size_t base = static_cast<std::size_t>(b) * stride;
                TileScores scores;
                scores.contamination = base < values.size() ? values[base] : 0.0f;
                scores.flaw = stride >= 2 && base + 1 < values.size() ? values[base + 1] : 0.0f;
                scores.anomaly = stride >= 3 && base + 2 < values.size() ? values[base + 2] : 0.0f;
                out.push_back(scores);
            }
        }
        return true;
    }

    std::uint32_t modelVersion() const override { return version_; }
    std::string name() const override { return "PaddleInference"; }

private:
    EdgeConfig::Inference config_;
    std::unique_ptr<paddle::Predictor> predictor_;
    std::string input_name_;
    std::uint32_t version_{0};
    bool loaded_{false};
};

}  // namespace

std::unique_ptr<IInference> makePaddleInference(const EdgeConfig::Inference& config) {
    return std::make_unique<PaddleInference>(config);
}

}  // namespace edge
