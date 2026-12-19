# HTTP API

English version: [API.md](API.md)

边缘服务默认监听 8080 端口。nginx 将 `/api/` 代理到该服务，并托管 Vue 看板。

| 端点 | 说明 |
|---|---|
| `GET /api/health` | 存活状态与 PLC 健康状态 |
| `GET /api/status` | 累计计数、运行时间、模型版本、后端名称、`shadow_mode`、最近判定 |
| `GET /api/results?limit=20` | 最近的单品判定，含缺陷详情 |
| `GET /api/defects?limit=20` | 最近的 FAIL/UNKNOWN 判定，含缺陷详情 |
| `GET /api/review?status=<pending/all>&limit=50` | 影子模式与 UNKNOWN 单元的人工复核队列 |
| `POST /api/review/{sequence}` | 记录经电子签名的实际处置（`PASS` / `FAIL`） |
| `GET /api/mes/records?since=0&limit=100` | 按偏移拉取 MES/eBR 导出缓冲（`ebr.inspection.v1`） |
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

相同的 `camera`、`defects`、`thresholds` 和 `shadow` 字段也会写入 `journal.jsonl`（阈值与影子标志参与校验和）；当 `database.backend=postgres` 时写入 `inspection_results.camera_id`、`inspection_results.defect_details`（JSONB）与 `inspection_results.shadow`。

## MES / eBR 导出

每个结果以 `record_type=inspection` 追加到 MES 输出缓冲（`mes.path`、`mes.line_id`）；每次已签名的人工处置追加一条关联的 `record_type=review` 记录。`GET /api/mes/records` 返回分页信封：

```json
{"schema": "ebr.inspection.v1", "line_id": "LINE-01", "total": 2, "since": 0, "next_since": 2, "records": [ ... ]}
```

`since` 为从 0 开始的记录偏移（默认 0），`limit` 限制在 1–500（默认 100）。inspection 记录包含 `sequence`、`camera`、`decision`、`confidence`、`model_version`、`timestamp_ns`、`thresholds`（污染物/瑕疵/异常）、`reason`、`defects`、`published_to_plc` 与 `shadow`；review 记录包含 `model_decision`、`disposition`、`operator`、`review_reason`、`meaning`、`signature` 与 `reviewed_at_ns`。缓冲在磁盘上仅追加，消费方可从 `next_since` 续传。配置：`[mes] enabled`、`path`、`line_id`。

## 人工复核队列

每个影子模式结果和 UNKNOWN 结果都会进入 `ReviewQueue`，并以仅追加的 `queued` / `reviewed` 事件持久化到 `review.jsonl`。`GET /api/review` 返回条目，包含模型判定、相机、原因、缺陷明细、`status`（`pending` / `reviewed`）、`disposition`、`operator`、`review_reason`、`meaning`、`signature`、`signature_valid` 与时间戳。

`POST /api/review/{sequence}` 记录人工处置：

```json
{"disposition": "PASS", "operator": "alice", "reason": "manual check, no visible contamination", "meaning": "human disposition"}
```

- `disposition` 必须为 `PASS` 或 `FAIL`；`operator` 与 `reason` 必填，`meaning` 默认为 `human disposition`。
- 边缘节点使用 `review.signing_key` 对 `sequence|disposition|operator|reason|meaning|reviewed_at_ns` 计算 HMAC-SHA256 签名；读取时 `signature_valid` 给出校验结果。
- 已复核处置不可修改：重复 POST 返回 `409`；未知序号返回 `404`；字段非法返回 `400`。
- `GET /api/status` 包含 `review_pending`；`/metrics` 暴露 `edge_review_pending` 与 `edge_review_reviewed_total`。
- 配置键：`[review] enabled`、`path`、`signing_key`（生产环境必须替换默认密钥）。

## 中央控制面 API

中央服务（`python3 -m central.server`）默认监听 8090 端口，提供 `/health`、`/metrics` 与 `/api/v1/*`。每个 `/api/v1/*` 请求都携带 `X-User` 与 `X-Role`（`operator`、`reviewer`、`qa`、`administrator`）；缺少请求头返回 `401`，权限不足返回 `403`。需要电子签名的变更操作必须提供 `meaning`，仅当 `signer` 与 `X-User` 一致时才接受。请求体结构、状态机与验证方案详见 `docs/CENTRAL.zh-CN.md`。

| 端点 | 最低角色 / 权限 | 说明 |
|---|---|---|
| `GET /health`、`GET /metrics` | 公开 | 存活检查；产线群 Prometheus 指标（`central_*`） |
| `GET /api/v1/models`、`GET /api/v1/models/{version}` | read | 模型注册中心、当前生效版本、回滚候选、签名迁移记录 |
| `POST /api/v1/models` | admin | 注册产物（`version`、64 位十六进制 `artifact_sha256`） |
| `POST /api/v1/models/{version}/transition` | esign | 电子签名分阶段晋升（`state`、`meaning`） |
| `POST /api/v1/models/{version}/rollback` | esign | 电子签名回滚到曾生效模型 |
| `GET /api/v1/lines/{line_id}/config`、`.../config/history` | read | 当前配置及签名有效性；版本历史 |
| `PUT /api/v1/lines/{line_id}/bounds`、`PUT .../config` | esign | 设置签名批准范围；在范围内更新配置 |
| `GET/POST /api/v1/archive/records`、`GET /api/v1/archive/blobs/{sha256}` | read | 归档记录列表/写入；块哈希校验 |
| `POST /api/v1/archive/blobs/{sha256}/legal-hold`、`.../purge`、`POST /api/v1/archive/purge` | admin | 法务保留；单块清理；批量到期清理（支持 `dry_run` 预览） |
| `POST /api/v1/monitoring/ingest`、`GET /api/v1/monitoring/summary` | read | 接收边缘 Prometheus 文本；各产线最新指标与告警 |
| `POST /api/v1/validation/runs`、`GET /api/v1/validation/reports`、`POST /api/v1/validation/reports/{report_id}/review` | esign / read | 执行 IQ/OQ/PQ、报告列表、复核人会签 |
| `GET /api/v1/verification/esignatures` | audit_read | 按产物类型校验全部已存储电子签名 |
| `GET /api/v1/audit`、`GET /api/v1/audit/verify` | audit_read | 审计事件列表；哈希链校验 |

错误统一返回 `{"error": "..."}`：`400` 校验失败、`401` 未认证、`403` 禁止访问、`404` 资源不存在、`409` 状态冲突。
