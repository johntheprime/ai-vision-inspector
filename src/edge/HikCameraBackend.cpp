#include "HikCamera.hpp"
#include "Logger.hpp"

#include <MvCameraControl.h>

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>

namespace edge {
namespace {

constexpr unsigned kPixelTypeMono8 = 0x01080001u;

class HikCamera final : public ICamera {
public:
    explicit HikCamera(const EdgeConfig::Camera& config) : config_(config) {}

    ~HikCamera() override { close(); }

    bool open() override {
        if (MV_OK != MV_CC_Initialize()) {
            EDGE_LOG_ERROR("MV_CC_Initialize failed");
            return false;
        }

        MV_CC_DEVICE_INFO_LIST devices = {0};
        if (MV_OK != MV_CC_EnumDevices(MV_GIGE_DEVICE, &devices) || devices.nDeviceNum == 0) {
            EDGE_LOG_ERROR("no Hikvision GigE cameras found");
            MV_CC_Finalize();
            return false;
        }
        if (config_.device_index >= devices.nDeviceNum) {
            EDGE_LOG_ERROR("camera device_index out of range: " << config_.device_index);
            MV_CC_Finalize();
            return false;
        }

        if (MV_OK != MV_CC_CreateHandle(&handle_, devices.pDeviceInfo[config_.device_index])) {
            EDGE_LOG_ERROR("MV_CC_CreateHandle failed");
            MV_CC_Finalize();
            return false;
        }
        if (MV_OK != MV_CC_OpenDevice(handle_, MV_ACCESS_Exclusive, 0)) {
            EDGE_LOG_ERROR("MV_CC_OpenDevice failed");
            MV_CC_DestroyHandle(handle_);
            handle_ = nullptr;
            MV_CC_Finalize();
            return false;
        }

        const int trigger_mode = config_.trigger_mode == "hardware" ? 1 : 0;
        if (MV_OK != MV_CC_SetEnumValue(handle_, "TriggerMode", trigger_mode)) {
            EDGE_LOG_ERROR("failed to set TriggerMode");
            close();
            return false;
        }
        if (trigger_mode == 1 && !config_.trigger_source.empty()) {
            if (MV_OK != MV_CC_SetEnumValueByString(handle_, "TriggerSource", config_.trigger_source.c_str())) {
                EDGE_LOG_WARNING("failed to set TriggerSource=" << config_.trigger_source
                                 << "; configure it in MVS and save to camera");
            }
        }
        if (MV_OK != MV_CC_SetFloatValue(handle_, "ExposureTime",
                                         static_cast<float>(config_.exposure_us))) {
            EDGE_LOG_WARNING("failed to set ExposureTime; using camera default");
        }
        if (MV_OK != MV_CC_StartGrabbing(handle_)) {
            EDGE_LOG_ERROR("MV_CC_StartGrabbing failed");
            close();
            return false;
        }

        open_ = true;
        EDGE_LOG_INFO("Hikvision camera opened, index=" << config_.device_index
                      << " trigger=" << config_.trigger_mode);
        return true;
    }

    void close() override {
        if (!open_ && handle_ == nullptr) return;
        if (handle_ != nullptr) {
            if (open_) MV_CC_StopGrabbing(handle_);
            MV_CC_CloseDevice(handle_);
            MV_CC_DestroyHandle(handle_);
            handle_ = nullptr;
        }
        MV_CC_Finalize();
        open_ = false;
    }

    std::optional<Image> grab(std::uint32_t timeout_ms) override {
        if (!open_ || handle_ == nullptr) return std::nullopt;

        MV_FRAME_OUT frame = {0};
        const unsigned timeout = timeout_ms == 0 ? config_.frame_timeout_ms : timeout_ms;
        if (MV_OK != MV_CC_GetImageBuffer(handle_, &frame, timeout)) return std::nullopt;

        const auto width = frame.stFrameInfo.nWidth;
        const auto height = frame.stFrameInfo.nHeight;
        const auto pixel_type = static_cast<unsigned>(frame.stFrameInfo.enPixelType);
        if (frame.pBufAddr == nullptr || width == 0 || height == 0 || pixel_type != kPixelTypeMono8) {
            EDGE_LOG_WARNING("unexpected frame format from Hikvision camera: pixel_type="
                             << pixel_type << " width=" << width << " height=" << height);
            MV_CC_FreeImageBuffer(handle_, &frame);
            return std::nullopt;
        }

        Image image;
        image.sequence = next_++;
        image.camera_id = "HIK-CAM-" + std::to_string(config_.device_index);
        image.timestamp_ns = nowNs();
        image.width = width;
        image.height = height;
        image.channels = 1;
        const auto* bytes = static_cast<const std::uint8_t*>(frame.pBufAddr);
        image.data.assign(bytes, bytes + static_cast<std::size_t>(width) * height);
        MV_CC_FreeImageBuffer(handle_, &frame);
        return image;
    }

    std::string name() const override { return "HikMvsCamera"; }

private:
    EdgeConfig::Camera config_;
    void* handle_{nullptr};
    bool open_{false};
    SequenceId next_{1};
};

}  // namespace

std::unique_ptr<ICamera> makeHikCamera(const EdgeConfig::Camera& config) {
    return std::make_unique<HikCamera>(config);
}

}  // namespace edge
