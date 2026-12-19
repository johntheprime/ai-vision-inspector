# 中央控制面

英文版本：[CENTRAL.md](CENTRAL.md)

中央控制面是位于 `central/` 下的独立 Python 3.10+ 服务（仅使用标准库与 SQLite），实现 `ARCHITECTURE.md` §8 与 §9 中的 GxP 管控：

- 电子签名的模型注册中心，支持分阶段晋升与回滚；
- 受电子签名批准范围约束的分产线配置；
- 仅追加、哈希链审计记录；
- 按内容寻址的归档，支持留存期执行与法务保留；
- 基于边缘 Prometheus 指标的产线群监控；
- IQ / OQ / PQ 验证生命周期与双签名报告；
- 跨记录电子签名校验。

边缘节点始终只提供建议：中央控制面绝不写 PLC 寄存器，也不掌管安全联锁。

## 快速开始

```bash
export CENTRAL_SIGNING_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

python3 -m central.server --db central/central.db --archive-dir central/archive --port 8090
curl http://127.0.0.1:8090/health
curl -H 'X-User: admin1' -H 'X-Role: administrator' http://127.0.0.1:8090/api/v1/models

python3 -m central.validation run --protocol ALL --operator qa1 \
  --key "$CENTRAL_SIGNING_KEY" --reviewer qa2 --output central_validation.json
python3 -m central.validation verify central_validation.json --key "$CENTRAL_SIGNING_KEY"

python3 -m unittest central.test_central central.test_validation -v
```

执行签名密钥至少 16 个字符，且不能是文档中给出的占位值（`central-dev-key`、`CHANGE_ME...`），否则 IQ 不会通过。请用 `secrets.token_hex(32)` 生成密钥，存放在仓库之外并做好备份：丢失密钥后将无法校验已存储的签名。`--signing-key` 可覆盖 `CENTRAL_SIGNING_KEY`。

## 模块

| 文件 | 职责 |
|---|---|
| `schema.sql` | SQLite 表结构；相同逻辑表对应 PostgreSQL 部署 |
| `esign.py` | 规范化 JSON 与 HMAC-SHA256 签名，绑定算法、记录、签名人、含义与时间戳 |
| `audit.py` | 仅追加哈希链审计事件与链校验 |
| `registry.py` | 版本化模型产物、分阶段状态机、电子签名状态迁移与回滚 |
| `config_service.py` | 电子签名批准范围及在范围内校验的分产线配置 |
| `archive.py` | 内容寻址存储、留存到期、法务保留、干跑清理 |
| `monitoring.py` | 解析边缘 Prometheus、推导时延分位数、告警规则、产线群指标暴露 |
| `validation.py` | IQ/OQ/PQ 方案执行器、签名报告、复核人会签、持久化 |
| `verification.py` | 扫描全部已存储签名并按产物类型报告失败 |
| `server.py` | 基于 `ThreadingHTTPServer` 的 HTTP API、RBAC 请求头、JSON 错误约定 |
| `service.py` | 将各模块装配到同一 SQLite 数据库与签名密钥 |

## 认证与 RBAC

所有 `/api/v1/*` 请求必须携带两个请求头：`X-User`（身份）与 `X-Role`（`operator`、`reviewer`、`qa` 或 `administrator`）。缺失或未知值返回 `401`；权限不足返回 `403`。这两个请求头是局域网范围内的约定，不等同于认证——生产环境应由反向代理或站点身份提供方终止 TLS 并认证用户。

| 角色 | 权限 |
|---|---|
| `operator` | `read` |
| `reviewer` | `read`、`audit_read` |
| `qa` | `read`、`audit_read`、`esign` |
| `administrator` | `read`、`audit_read`、`esign`、`admin` |

需要电子签名的变更操作必须提供非空 `meaning`，且 `signer` 与 `X-User` 一致（缺省即请求用户）。错误统一返回 `{"error": "..."}`，状态码为 `400`、`401`、`403`、`404`、`409` 或 `500`。

## HTTP API 摘要

| 端点 | 权限 | 说明 |
|---|---|---|
| `GET /health` | 公开 | 存活检查 |
| `GET /metrics` | 公开 | Prometheus 格式的产线群指标 |
| `GET /api/v1/models` | read | 模型列表、当前生效版本、可回滚候选 |
| `POST /api/v1/models` | admin | 注册产物（`version`、64 位十六进制 `artifact_sha256`，可选元数据/指标） |
| `GET /api/v1/models/{version}` | read | 模型详情与签名状态迁移 |
| `POST /api/v1/models/{version}/transition` | esign | 电子签名状态迁移（`state`、`meaning`） |
| `POST /api/v1/models/{version}/rollback` | esign | 回滚到之前生效过的模型 |
| `GET /api/v1/lines/{line_id}/config` | read | 当前配置、配置与范围签名有效性 |
| `GET /api/v1/lines/{line_id}/config/history` | read | 配置版本历史（含已替代版本） |
| `PUT /api/v1/lines/{line_id}/bounds` | esign | 设置电子签名批准范围 |
| `PUT /api/v1/lines/{line_id}/config` | esign | 在批准范围内更新配置 |
| `GET /api/v1/archive/records?line_id=&limit=` | read | 归档记录列表与统计 |
| `POST /api/v1/archive/records` | read | 写入内容寻址记录（可选 `content_base64`、`retention_days`） |
| `GET /api/v1/archive/blobs/{sha256}` | read | 块元数据及内容哈希校验标记 `verified` |
| `POST /api/v1/archive/blobs/{sha256}/legal-hold` | admin | 设置/解除法务保留（`hold: true|false`） |
| `POST /api/v1/archive/blobs/{sha256}/purge` | admin | 清理单个已到期且未保留的块 |
| `POST /api/v1/archive/purge` | admin | 清理全部到期块；`dry_run: true` 仅预览 |
| `POST /api/v1/monitoring/ingest` | read | 按 `line_id` 接收边缘 Prometheus 文本 |
| `GET /api/v1/monitoring/summary?line_id=` | read | 各产线最新指标与告警 |
| `POST /api/v1/validation/runs` | esign | 执行 `IQ`、`OQ`、`PQ` 或 `ALL` 并保存签名报告 |
| `GET /api/v1/validation/reports?protocol=&limit=` | read | 已保存报告列表及签名有效性 |
| `POST /api/v1/validation/reports/{report_id}/review` | esign | 由独立复核人会签报告 |
| `GET /api/v1/verification/esignatures` | audit_read | 校验全部已存储签名 |
| `GET /api/v1/audit?limit=` | audit_read | 最近审计事件 |
| `GET /api/v1/audit/verify` | audit_read | 校验哈希链并返回 `first_bad_id` |

## 模型注册中心

状态：`DEVELOPED → VALIDATED → SHADOW → CANARY → ACTIVE → DEPRECATED`。

- 注册要求正整数 `version` 与 64 位小写十六进制 `artifact_sha256`；重复的版本或产物哈希返回 `409`。
- 状态迁移分阶段：`DEVELOPED→VALIDATED`；`VALIDATED→SHADOW|DEPRECATED`；`SHADOW→CANARY|DEPRECATED`；`CANARY→ACTIVE|DEPRECATED`；`ACTIVE→DEPRECATED`。其他迁移返回 `409`。
- 模型晋升为 `ACTIVE` 时，原 `ACTIVE` 模型会自动转为 `DEPRECATED`（同样带签名迁移记录），并递增 `times_active`。
- 每条迁移对 `{version, from_state, to_state, signed_at, artifact_sha256, ...}` 签名；`verify_transition` 可发现篡改。
- 回滚（`POST .../rollback`）的目标必须是曾为 `ACTIVE` 的 `DEPRECATED` 模型：当前模型转为 `DEPRECATED`，目标模型重新激活，两条迁移与审计事件一并记录。`rollback_candidates` 列出最近两个曾生效的模型。

## 受约束的分产线配置

范围按产线批准并电子签名：

```json
{
  "thresholds": {
    "contamination": {"min": 0.3, "max": 0.9},
    "flaw": {"min": 0.4, "max": 0.95},
    "anomaly": {"min": 0.35, "max": 0.9}
  },
  "roi": {
    "x": {"min": 0, "max": 1000},
    "y": {"min": 0, "max": 1000},
    "w": {"min": 32, "max": 1024},
    "h": {"min": 32, "max": 1024}
  }
}
```

配置必须落在批准范围内：

```json
{
  "thresholds": {"contamination": 0.6, "flaw": 0.65, "anomaly": 0.55},
  "roi": {"x": 10, "y": 20, "w": 640, "h": 480},
  "preprocess": {"tile_size": 224, "stride": 112}
}
```

三个阈值均为必填且必须在范围内；未知键一律拒绝。若批准了 ROI 范围，则 `roi` 必填并包含 `x`、`y`、`w`、`h`，且按范围校验（`w`、`h` 必须为正）。`preprocess` 仅接受正整数 `tile_size` 与 `stride`。每次更新获得下一个 `config_version`，旧配置标记为 `SUPERSEDED`，签名覆盖 `{line_id, config_version, config}`。若已存范围签名无效，配置更新会被拒绝。越界输入返回 `400`，错误信息中给出对应范围。

## 审计链

每次状态变更都会追加一条 `audit_events` 记录，包含 `timestamp`、`actor`、`role`、`action`、`payload`、`prev_hash`、`hash`，其中 `hash = SHA-256(canonical({timestamp, actor, role, action, payload, prev_hash}))`，首条记录链接 64 个零。系统没有修改或删除接口。`GET /api/v1/audit/verify` 顺序遍历哈希链，返回 `{"valid": bool, "count": N, "first_bad_id": id|null}`。

## 归档、留存期与法务保留

- `store` 按 SHA-256 存储内容（或元数据的规范化字节），相同内容去重，并记录 `retention_days`（默认取服务配置，365）。重复写入有效块会延长留存期；重复写入已清理的摘要会在新留存期下恢复。
- `purge_expired(now, dry_run)` 删除 `retention_until <= now` 且未处于法务保留的块文件并标记 `purged_at`；`dry_run` 返回 `would_purge` 与候选哈希，不触碰磁盘与数据库。
- `request_purge` 对尚在留存期内的块返回 `409`，对法务保留块返回 `409`，对已清理块幂等返回。
- `set_legal_hold` 在解除前同时阻止到期清理与手动清理；清理与保留操作均写入审计。`stats` 报告有效/保留块数量及有效字节数。

## 产线群监控

`POST /api/v1/monitoring/ingest` 接收边缘 `GET /metrics` 原始文本，解析 Prometheus 样本，并按产线保存推导快照：按判定分类的件数、件/分钟、由直方图桶插值得到的判定时延 p50/p99、故障计数、模型版本、影子模式与 PLC 健康状态。摘要按产线评估告警规则：

| 告警 | 级别 | 规则 |
|---|---|---|
| `plc_unhealthy` | critical | `edge_plc_healthy == 0`（失效安全条件） |
| `latency_p99_high` | warning | 判定时延 p99 > 0.5 s |
| `camera_qc_failures` | warning | 相机质检失败数 > 0 |
| `shadow_mode_active` | info | 产线处于影子模式（无生产授权） |

`GET /metrics` 暴露 `central_lines`、`central_units_total{line_id,decision}`、`central_units_per_minute`、`central_latency_p50_seconds`、`central_latency_p99_seconds`、`central_plc_errors_total`、`central_camera_qc_failures_total`、`central_shadow_mode` 与 `central_model_version_info{line_id,version}`。

## 验证生命周期（IQ / OQ / PQ）

每项检查都在全新的临时 SQLite 数据库与归档目录中执行，因此验证过程不会改动生产数据。报告使用 `validation.report.v1` 结构，包含 `report_id`、`protocol`、`system`、`operator`、`executed_at`、`checks[]`（`id`、`protocol`、`title`、`status`、`detail`、`duration_ms`）、`summary`（`total`、`passed`、`failed`、`status`）与 `signature`。执行操作员对报告正文签名；另一位复核人再对“正文 + 执行签名”追加 `review_signature`。任何篡改都会导致校验失败。

| 方案 | 检查 id | 证明内容 |
|---|---|---|
| IQ | `iq.runtime` | Python（3.10+）与平台受支持 |
| IQ | `iq.signing_key` | 站点专属密钥（>= 16 字符、非占位值）及签名/验签往返 |
| IQ | `iq.schema` | 新库表结构可应用、必需表齐全、审计链初始有效 |
| IQ | `iq.archive` | 归档目录可写、内容寻址往返校验通过 |
| IQ | `iq.utc_clock` | 带时区的 UTC 时钟，漂移 < 5 s |
| OQ | `oq.model_registry` | 分阶段晋升门禁、非法迁移与重复产物拒绝、签名绑定 |
| OQ | `oq.model_rollback` | 激活时自动替代、签名回滚、全部迁移签名有效 |
| OQ | `oq.bounded_config` | 范围签名、越界拒绝、版本递增/替代、篡改检测 |
| OQ | `oq.audit_chain` | 哈希链校验并在精确事件号发现 payload 篡改 |
| OQ | `oq.monitoring` | 指标接收、直方图 p50/p99、全部告警规则、群指标暴露 |
| OQ | `oq.archive_retention` | 干跑预览准确、到期清理、法务保留阻止清理、解除后清理 |
| PQ | `pq.production_campaign` | 7 天双产线演练：模型生命周期、范围/配置、28 条指标样本、归档记录、审计链、签名扫描 |
| PQ | `pq.ingest_throughput` | 15 s 内接收 200 条指标样本 |
| PQ | `pq.retention` | 30/365 天混合留存策略、法务保留保留、审计链完好 |
| PQ | `pq.esign_roundtrip` | 双签名报告往返及篡改摘要拒绝 |

命令行：

```bash
# 执行全部方案，复核会签并存入中央数据库
python3 -m central.validation run --protocol ALL --operator qa1 --reviewer qa2 \
  --key "$CENTRAL_SIGNING_KEY" --db central/central.db --output validation.json
# 校验报告文件签名（退出码 0 有效，2 无效）
python3 -m central.validation verify validation.json --key "$CENTRAL_SIGNING_KEY"
```

`run` 的退出码：`0` 全部检查通过，`1` 至少一项失败（例如使用默认开发密钥执行 IQ）。通过 HTTP 调用 `POST /api/v1/validation/runs` 时使用服务签名密钥执行并保存报告；`POST .../reports/{report_id}/review` 追加复核人签名（必须不同于执行操作员；重复复核返回 `409`）。保存报告与复核签名会写入 `validation.report` / `validation.review` 审计事件。

## 电子签名校验

`GET /api/v1/verification/esignatures`（或 `python3 -m central.verification --db central/central.db --archive-dir central/archive --signing-key "$CENTRAL_SIGNING_KEY"`）会校验所有已存储的 `model_transition`、`line_config`、`config_bounds`、`validation_report` 与 `validation_review` 签名，返回 `{"valid": bool, "checked": N, "failures": [{"kind", "ref", "signer"}], "by_kind": {...}}`；若存在无效签名，命令行以 `1` 退出。

## 运行说明

- 主机服务：将 `deploy/central.service` 复制到 `/etc/systemd/system/`，创建权限为 `0600` 的 `/etc/edge-ai/central.env` 并写入 `CENTRAL_SIGNING_KEY=<secret>`，然后启用该单元。默认状态路径为 `/var/lib/edge-ai/central.db` 与 `/var/lib/edge-ai/archive`。
- 请将 SQLite 数据库、归档目录与签名密钥一并备份；恢复后通过签名扫描与 `GET /api/v1/audit/verify` 验证一致性。
- 服务应部署在终止 TLS 的反向代理之后，由站点身份提供方向上游注入可信的 `X-User` 与 `X-Role` 请求头；不要把 `/api/v1/` 直接暴露给不可信网络。
- SQLite 适用于单机部署与本地验证；多主机或高可用部署时，表结构对应到 PostgreSQL（见 `ARCHITECTURE.md` §8），并以对象存储替代本地归档目录。
- 边缘到中央的自动对接尚未接线：边缘节点暴露 `/metrics` 与 MES 发件箱，中央控制面通过 API/CLI 接收指标与归档记录；推送代理或 gRPC/S3 传输属于部署集成工作。
