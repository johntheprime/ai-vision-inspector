# HTTP API

English version: [API.md](API.md)

边缘服务默认监听 8080 端口。nginx 将 `/api/` 代理到该服务，并托管 Vue 看板。

| 端点 | 说明 |
|---|---|
| `GET /api/health` | 存活状态与 PLC 健康状态 |
| `GET /api/status` | 累计计数、运行时间、模型版本、后端名称、`shadow_mode`、最近判定 |
| `GET /api/results?limit=20` | 最近的单品判定，含缺陷详情 |
| `GET /api/defects?limit=20` | 最近的 FAIL/UNKNOWN 判定，含缺陷详情 |
| `GET /metrics` | Prometheus 指标：判定计数、延迟直方图、故障计数、健康、模式、模型版本 |

`limit` 被限制在 1–200。API 响应为 `application/json; charset=utf-8`；`/metrics` 为 `text/plain; version=0.0.4; charset=utf-8`。

## Prometheus 指标

`GET /metrics` 暴露 `edge_units_total{decision="PASS|FAIL|UNKNOWN"}`、`edge_units_per_minute`、`edge_uptime_seconds`、`edge_shadow_mode`、`edge_plc_healthy`、`edge_model_version_info{version="N"}`，计数器 `edge_plc_errors_total`、`edge_camera_timeouts_total`、`edge_camera_qc_failures_total`、`edge_preprocessing_failures_total`、`edge_inference_failures_total`、`edge_deadline_misses_total`、`edge_journal_failures_total`、`edge_uplink_failures_total`，以及 `edge_decision_latency_seconds` 直方图（触发到发出，0.05–2 s 桶及 `+Inf`）。该端点刻意放在 `/api/` 之外，便于抓取代理在监控网段暴露。

## 判定对象

```json
{
  "sequence": 184,
  "camera": "SIM-CAM-01",
  "decision": "FAIL",
  "confidence": 0.81,
  "model_version": 1,
  "timestamp_ns": 1765881234567890000,
  "reason": "contamination 0.912000 > 0.550000; surface flaw 0.731000 > 0.550000",
  "defects": [
    {
      "type": "contamination",
      "score": 0.912,
      "threshold": 0.55,
      "tile_index": 5,
      "tile_rect": [448, 96, 224, 224],
      "reason": "contamination 0.912 > 0.55 at tile 5 rect=[448,96,224,224]"
    }
  ],
  "published_to_plc": true,
  "shadow": false
}
```

- `camera` 是产生该帧的相机。模拟器返回 `SIM-CAM-01`，MVS 后端返回 `HIK-CAM-<device_index>`。多相机产线上，回答“哪台相机导致的”就是筛选该字段。
- `reason` 是单品级可读说明。`defects` 是结构化明细：每个超标类别（污染物、瑕疵、异常）一条；若 UNKNOWN 由相机、推理、超时或 PLC 故障引起，则有一条 `system` 记录。
- `tile_index` 和 `tile_rect` 用源图像素定位可疑图块，几何与 `Preprocessor` 一致。
- `shadow` 在 `decision.shadow_mode=true` 时为 `true`：该判定仅记录供人工判定，`published_to_plc` 恒为 `false`，PLC 从未收到指令。`/api/status` 通过 `"shadow_mode": true|false` 报告当前模式。
- PASS 结果的 `defects` 为空数组；`/api/defects` 完全不包含 PASS。

相同的 `camera`、`defects` 和 `shadow` 字段也会写入 `journal.jsonl`（影子标志参与校验和）；当 `database.backend=postgres` 时写入 `inspection_results.camera_id`、`inspection_results.defect_details`（JSONB）与 `inspection_results.shadow`。
