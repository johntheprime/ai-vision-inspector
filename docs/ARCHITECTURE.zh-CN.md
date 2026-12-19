# AI 识别系统 / 缺陷检测系统 — 架构 v0.1

| | |
|---|---|
| 状态 | 实现进行中 — 阶段 2 已完成；阶段 4 中央控制面与 GxP 管控（模型注册中心、受约束配置、哈希链审计、归档/留存、产线群监控、电子签名 IQ/OQ/PQ）已实现并本地验证；阶段 3 各后端代码已完成，待现场 SDK 验证；阶段 1 已在合成采集图上训练出冒烟模型；阶段 0/5 推进中 |
| 版本 | v0.7（实现进度见 §16） |
| 日期 | 2026-12-18 |
| 范围 | 多产线食品/药品生产检测，中央模型管理 |
| 决策责任人 | 生产 + 质量保障 + 控制工程 + 数据科学（联合签批） |

> **维护规则：** 本文档是架构的唯一事实来源。当实现变更修改了本文描述的组件、接口、约定或部署方式时，必须在同一次变更中更新本文档及其中文/英文对应版本。参见 `AGENTS.md`。

English version: [ARCHITECTURE.md](ARCHITECTURE.md)

---

## 1. 已确认的约束

以下不是假设，而是需求调研的结论。

| 领域 | 决策 | 对设计的影响 |
|---|---|---|
| 产品 | 食品 / 药品 | 卫生、冲洗、GxP 管控、严格追溯 |
| 缺陷 | 污染物 + 表面瑕疵 | 目标小、低对比度、稀有；污染物类别是开放集合 |
| 输出 | 单品 PASS/FAIL | 对外约定简单；内部保留定位信息用于根因分析 |
| 线速 | < 100 件/分钟，每条产线一台相机 | 约 600 ms 判定预算；足以容纳两阶段逻辑 |
| 相机 | 海康威视 GigE Vision + 硬件触发 | 确定性采集；MVS SDK；频闪同步 |
| 剔除 | Modbus TCP 对接 PLC | 寄存器约定、序列号、看门狗、默认失效安全 |
| 边缘硬件 | x86 服务器 + NVIDIA GPU | Paddle Inference C++ + TensorRT；C++17 服务 |
| 现有数据 | 几百张已标注图像 | 迁移学习、数据增强、强制数据审计门禁 |
| 首要指标 | 零误收（绝不流出受污染产品） | 阈值偏向剔除；需要统计签批流程 |
| 拓扑 | 多产线、中央模型注册中心 | 版本化发布、车队配置、中央审计与监控 |
| 合规 | 图像留存、PLC 掌握联锁、GxP / 21 CFR Part 11 | 不可篡改审计链、电子签名、验证生命周期 |

---

## 2. 现实校验：“零误收”需要重新定义

这是本文档中最重要的一句话：**几百张图像无法证明零误收。** 若在 *n* 个受污染测试样本中观察到 0 次漏检，则漏检率的单侧 95% 置信上界约为 `3/n`（三法则）。

| 证据 | 可以合理声称的结论 |
|---|---|
| 300 个受污染样本中 0 次漏检 | 95% 置信下漏检率 < 约 1% |
| 3,000 个受污染样本中 0 次漏检 | 95% 置信下漏检率 < 约 0.1% |
| 30,000 个受污染样本中 0 次漏检 | 95% 置信下漏检率 < 约 0.01% |

几百张*总*图像中，受污染样本几乎肯定远少于 300 个。因此：

1. 字面的“零误收”主张替换为**带置信上界的成本加权漏检率目标**，由 QA 确认（建议默认值：95% 置信下 < 0.1%）。
2. 在锁定的测试集足够大之前，系统运行在**影子模式**：给出判定但不主导剔除；每件产品由人工处置。影子数据随后成为测试集。
3. 生产环境中 PLC 配置为**失效安全（fail-closed）**：任何视觉故障、判定过期或未知结果都会触发剔除 + 报警。安全联锁完全保留在 PLC。

这样既保留了业务意图（“绝不有意流出受污染产品”），又让该主张可审计，而不是一句口号。

---

## 3. 系统拓扑

```mermaid
flowchart LR
    sensor[光电传感器] --> cam["海康机器人 MV-CS050-10GM"]
    cam --> edge["edge_server C++17"]
    edge --> plc["PLC（Modbus TCP）"]
    plc --> reject[剔除执行机构]
    edge --> pg[("PostgreSQL")]
    edge --> nginx["局域网 nginx"]
    nginx --> browser["Vue3 看板"]
    registry[中央模型注册中心] -.-> edge
```

边缘节点的详细视图如下（图中标签保留英文标识符，便于对照代码）：

```
                         OT network (isolated VLAN)
 ┌──────────────────────────────────────────────────────────────────┐
 │ Line N edge node (x86 + NVIDIA GPU)                              │
 │                                                                  │
 │  Hikvision GigE cam  ──trigger/strobe──▶  Acquisition service    │
 │        ▲                                      │                  │
 │   photoelectric /                             ▼                  │
 │   encoder sensor                        Preprocess + tiling      │
 │                                               │                  │
 │                                               ▼                  │
 │                                   Paddle Inference + TensorRT    │
 │                                               │                  │
 │                                               ▼                  │
 │                                  Patch aggregation + anomaly gate│
 │                                               │                  │
 │                                               ▼                  │
 │                                     Unit decision (PASS/FAIL)    │
 │                                      │              │            │
 │                          Modbus TCP  │              │ journal    │
 │                                      ▼              ▼            │
 │                             PLC (safety owner)  Local archive    │
 │                                      │                           │
 │                                      ▼                           │
 │                              Reject actuator                     │
 └──────────────────────────────────────────────────────────────────┘
                    │ gRPC + object storage (firewalled)
                    ▼
 ┌──────────────────────────────────────────────────────────────────┐
 │ Central control plane                                            │
 │  Model registry │ Config + e-sign │ Audit trail │ Fleet monitor  │
 │  Image / decision archive │ Prometheus + Grafana                 │
 └──────────────────────────────────────────────────────────────────┘
```

边界规则：边缘节点只能提出判定；只有 PLC 可以执行动作。边缘节点绝不写入安全联锁。

---

## 4. 单品生命周期 — 一次完整的系统流转

1. 光电传感器检测到产品，向相机和频闪灯发出硬件触发；相机采集一帧；PLC 递增 `sequence_id`。
2. 采集服务通过海康威视 MVS SDK 读取图像，打上 `sequence_id` 与单调时间戳，推入有界环形缓冲区；在此执行基础图像质量检测（模糊、过曝、曝光）。
3. 预处理执行 ROI 裁剪、光照归一化和重叠分块（例如 2448×2048 图像 → 4×4 分块，15% 重叠）。
4. 推理服务将全部分块作为一个批次运行图块分类器，并基于图块嵌入计算每块的异常分数。
5. 聚合器将分块分数归约为单品判定：仅当最大污染物概率、最大表面瑕疵概率和最大异常分数都低于冻结阈值时为 PASS。Top-K 可疑分块随记录保留。
6. 判定发布器将 `sequence_id`、判定、置信度、模型版本和时间戳写入 PLC Modbus 寄存器块，然后等待应答。
7. PLC 将 `sequence_id` 映射到剔除移位寄存器，经过固定距离延时后在剔除站执行动作。视觉系统不在执行路径中。
8. 图像、分块、分数、判定、结构化缺陷详情（类别、分数、阈值、图块索引/矩形、原因）、来源 `camera_id`、模型版本、阈值、PLC 应答及任何人工覆盖操作追加到本地日志，并异步上传到中央归档。局域网看板通过 `/api/results` 与 `/api/defects` 读取同样的详情。
9. 中央服务记录审计事件、更新车队指标，并按规定的 SOP 保留记录。

若第 6 步超过 `T_decision`（建议 500 ms）或心跳过期（建议 2 s），PLC 将该产品视为 UNKNOWN → 剔除 + 报警。任何故障都不会静默放行。

**影子模式（`decision.shadow_mode=true`）：** 第 1–5、8–9 步照常执行，但跳过第 6 步——边缘节点不写 PLC 判定寄存器，也不下达剔除指令。每条结果都带有 `shadow=true` 和 `published_to_plc=false` 写入日志并通过 API 暴露；每个产品均由人工判定，这些记录成为候选测试集数据。视觉故障（相机超时、图像质量检查、推理失败、超时）仍产生 UNKNOWN。在取得任何生产授权前，影子模式是强制关卡（§11）。

---

## 5. 视觉流水线设计

### 5.1 采集与照明

- 相机：海康威视 GigE Vision 工业相机，单色，全局快门。具体型号、镜头和工作距离仍为待定项（见 §13）。
- 触发：来自光电传感器或编码器的硬件触发；相机曝光与 LED 频闪由同沿驱动。明确排除软件触发——其时序确定性不足。
- 照明：频闪 LED 穹顶/环形漫射光源。照明控制是测量系统的一部分，而非附件；光照漂移是现场故障的首要来源。
- 采集封装层职责：SDK 生命周期、GigE 瞬时错误重试、帧缓冲、`sequence_id` 标记、曝光/模糊质检，以及用于无硬件开发的模拟器模式。

### 5.2 既然输出是单品级，为什么还要分块

一张缩放后的全图可能让 10 像素的污染物消失。分块让目标保持被网络看见，同时对外约定仍是 PASS/FAIL。它也为异常分支提供干净的产品图块用于学习，并让 QA 获得带标注的位置用于根因分析，而无需承诺像素级掩膜这一产品功能。

### 5.3 模型策略

混合方案，刻意保守：

| 分支 | 作用 | 技术 |
|---|---|---|
| 监督式图块分类器 | 已知污染物 + 表面瑕疵 | PaddleClas，ImageNet 预训练的 PP-LCNetV2 / MobileNetV3-small 骨干，在图块上微调 |
| 异常门禁 | 从未见过的污染物类型 | 在倒数第二层嵌入空间做 kNN，仅用无缺陷产品图块拟合 |
| 聚合器 | 由图块分数得到单品判定 | 最大池化 + 冻结阈值；保留 Top-K 图块 |

- 两个输出头或两次微调：一个针对污染物，一个针对表面瑕疵，以便独立调阈值。
- 阈值在验证数据上标定，在锁定测试集开封前冻结；只能通过电子签名的发布流程修改。
- 推理：Paddle Inference C++ API，TensorRT FP16，引擎在启动时构建并缓存，产线启动前预热，批次大小 = 图块数量。
- 部署路径：训练使用 Python/Paddle（PP-LCNetV2 结构由 `training/pplcnet_v2.py` 独立复现）；生产推理使用原生 C++ API（`paddle::AnalysisConfig` → `CreatePredictor` → `GetInput`/`Run`/`GetOutput`）。`src/edge/PaddleInferenceBackend.cpp` 在 `IInference` 后实现该路径。通过 `-DEDGE_WITH_PADDLE=ON -DPADDLE_ROOT=<paddle_inference root>` 启用。选项关闭时，桩实现抛出明确错误，使模拟器构建保持自包含。
- 模型约定：导出目录包含 `model.pdmodel` + `model.pdiparams`；一个浮点输入 `[batch, 1, H, W]` 归一化到 0..1；一个输出 `[batch, 3]`，顺序为污染物、瑕疵、异常。输出布局不同则需要适配后端。训练与 C++ 的 `[preprocess] stride` 必须使用同一图块网格（当前为 224 图块 / 112 步长），保证运行时遇到的每个图块在训练中都已被标注。
- 异常分支初期仅提供建议：只能将 PASS 降级为 FAIL，绝不能将 FAIL 升级为 PASS。

理由：仅靠监督分类会漏掉训练集中不存在的污染物类型。异常分支在没有为每种污染物标注的情况下弥补这一缺口。

### 5.4 时延预算（设计点：60 件/分钟）

| 阶段 | 预算 |
|---|---|
| 触发 → 曝光 → 读出 → GigE 传输 | ~110 ms |
| ROI、归一化、分块 | ~40 ms |
| 图块推理，16 块，TensorRT FP16 | ~120 ms |
| 聚合与阈值判定 | ~5 ms |
| Modbus 写入 + 应答 | ~20 ms |
| **合计** | **~295 ms** |
| **允许** | **~1000 ms** |

约 3 倍余量用于吸收 GPU 争用、网络上传和未来模型增长。队列背压策略：若判定队列跟不上，最旧的未判定产品标记为 UNKNOWN 并剔除——绝不静默放行。

---

## 6. PLC / 剔除约定

**归属：** 控制工程团队掌握安全联锁、剔除时序和推出机构执行。视觉系统提供带标记的判定建议和健康状态。这一点在架构中不可协商。

**寄存器块（由 `ModbusPlc` 实现；基地址需与 PLC 品牌/型号确认）：**

| 字段 | 类型 | 16 位保持寄存器，相对于 `plc.register_base` 的偏移 |
|---|---|---|
| `sequence_id` | uint32 | 0–1（高字在前） |
| 判定 | uint16 | 2 — 0 PASS，1 FAIL，2 UNKNOWN/FAULT |
| 置信度 | uint16 | 3 — 缩放 0–10000 |
| 模型版本 | uint16 | 4 — 低 16 位 |
| 视觉时间戳 | uint32 | 5–6 — epoch 毫秒，高字在前 |
| 心跳翻转位 | uint16 | 7 |
| 判定校验和 | uint16 | 8 — 对序列号、判定、置信度、版本、时间戳、心跳做 FNV-1a，非零 |
| 应答 | uint16 | 9 — 边缘节点清零，PLC 写非零值 |

32 位字段占两个保持寄存器，因此整个数据块占偏移 0–9（按传统记法即 40001–40010）。`plc.register_base` 是首个寄存器的 Modbus 协议地址；当 PLC 把 40001 映射到地址 0 时保持为 0 即可。

**应答握手：** 边缘节点写入全部十个寄存器并将偏移 9 清零，随后轮询偏移 9，直到 PLC 写入非零值或 `decision_timeout_ms` 超时。未收到应答的写入与写入被拒绝完全等同对待：失效安全 UNKNOWN + 重试。缺少应答绝不静默放行。

**时序规则**

- 视觉系统必须在触发后 `T_decision` = 500 ms 内发布判定；迟到的判定按 UNKNOWN 丢弃。
- 心跳每 500 ms 翻转一次；超过 2 s 未更新则触发产线报警。
- PLC 维护以传感器计数为索引的移位寄存器，并按固定距离延时触发剔除。视觉系统不直接控制执行机构。
- Modbus TCP 没有认证机制。网络为隔离的 OT VLAN，配有防火墙规则，无互联网路由。这是补偿性控制，而非安全声明。

---

## 7. 边缘软件架构

语言/运行时：所有边缘服务使用 C++17（与仓库定位和 Paddle Inference C++ API 一致）；训练使用 Python 3.10+。热路径使用线程而非进程；仅在值得做崩溃隔离处引入进程边界。

| 模块 | 职责 |
|---|---|
| `camera/` | 海康威视 MVS SDK 封装、触发/频闪、帧质检、模拟器 |
| `preprocess/` | ROI、归一化、分块、批次组装 |
| `inference/` | Paddle Inference 会话、TensorRT 引擎、预热、图块打分 |
| `aggregation/` | 异常门禁、阈值判定、Top-K 保留、单品判定 |
| `decision/` | 以 `sequence_id` 为键的有序队列、截止时间执行 |
| `plc/` | libmodbus TCP 客户端、十寄存器判定块、应答轮询、心跳、看门狗、失效安全 |
| `journal/` | 追加式判定日志（含相机 ID 与结构化缺陷详情）、本地图像环形缓冲、留存策略 |
| `uplink/` | gRPC 客户端、带背压与重试的异步上传 |
| `hmi/` | 本地操作视图、复核队列、电子签名覆盖 |
| `common/` | 配置、结构化日志、指标、NTP 时间同步、健康检查 |

已实现的操作员路径：`ReviewQueue` 将影子/UNKNOWN 单元及其复核处置持久化到 `review.jsonl`；HTTP API 暴露 `GET /api/review` 与 `POST /api/review/{sequence}`；每次处置带 HMAC-SHA256 电子签名（`Sha256.cpp`），绑定序号、处置、操作员、理由、含义和时间戳。Vue 看板包含复核面板；`/api/status` 与 `/metrics` 报告待复核/已复核数量。

失效模式是显式的：相机断开 → 产线报警 + 失效安全；GPU 内存不足 → 回退到更小批次，再不行则 UNKNOWN；上行链路中断 → 本地日志吸收，恢复后继续上传；PLC 不可达 → UNKNOWN 并报警，绝不 PASS。

---

## 8. 中央控制面

- **实现：** `central/` 是独立的 Python 3.10+ 服务（标准库 + SQLite），以 HTTP 提供接口，采用局域网范围的 RBAC 请求头（`X-User`、`X-Role`：`operator`、`reviewer`、`qa`、`administrator`）；详见 `docs/CENTRAL.zh-CN.md`。`central/server.py` 提供服务，`central/service.py` 将各模块装配到同一数据库与签名密钥。
- **模型注册中心：** 不可变制品，附带版本、64 位十六进制产物 SHA-256、训练数据哈希、指标报告和审批元数据。发布状态 `DEVELOPED → VALIDATED（电子签名） → SHADOW → CANARY → ACTIVE → DEPRECATED`；模型激活为 ACTIVE 时自动将原 ACTIVE 版本转为 DEPRECATED，电子签名回滚可恢复到曾生效的版本（保留最近两个候选）。
- **配置服务：** 每条产线的阈值和 ROI 始终限定在电子签名批准范围内（`PUT /api/v1/lines/{line_id}/bounds`）；越界配置会被拒绝，每次更新递增 `config_version` 并替代旧配置，更新前要求范围签名有效。
- **审计服务：** 对每次模型注册/发布/回滚、范围/配置变更、归档保留/清理以及验证报告/复核做仅追加、哈希链记录（`central/audit.py`）；不提供修改或删除接口；`GET /api/v1/audit/verify` 可定位首个被篡改事件。
- **归档：** 内容寻址存储（`central/archive.py`），支持逐记录留存期（默认 365 天）、阻止清理的法务保留、干跑清理预览（`dry_run`）与到期清理；留存期未到或处于法务保留时拒绝手动清理。
- **监控：** Prometheus 指标——件/分钟、判定时延 p50/p99、PASS/FAIL/UNKNOWN 占比、异常分数分布、Modbus 错误、相机质检失败、当前模型版本。边缘侧已在 `GET /metrics`（`HttpServer::metricsResponse`）暴露。中央接收端点（`POST /api/v1/monitoring/ingest`）解析边缘 Prometheus 文本，由直方图桶推导 p50/p99，评估告警规则（`plc_unhealthy` critical、`latency_p99_high` warning > 0.5 s、`camera_qc_failures` warning、`shadow_mode_active` info），并在 `GET /metrics` 暴露 `central_*` 产线群指标；Grafana 看板部署于其上。
- **验证生命周期：** `central/validation.py` 在隔离的临时工作区执行 IQ/OQ/PQ 方案（15 项检查），生成可双签名的 `validation.report.v1` 报告，存入中央数据库，并通过 `POST /api/v1/validation/runs` 与 `.../reports/{id}/review` 暴露。
- **电子签名：** HMAC-SHA256 签名绑定规范化记录、签名人、含义与时间戳，覆盖边缘复核处置（`Sha256.cpp`）及中央状态迁移/范围/配置/验证报告（`central/esign.py`）；`GET /api/v1/verification/esignatures` 扫描全部已存储签名。
- **传输：** 当前边缘↔中央集成约定为 HTTP/JSON；目标部署以 PostgreSQL 和 S3 兼容对象存储替代本地 SQLite/归档目录，并可将 API 包装为 gRPC/protobuf。本范围不需要 MQTT。边缘到中央的自动推送尚未接线：边缘暴露 `/metrics` 与 MES 缓冲，由推送代理或集成服务转发。
- **MES / eBR 关联（边缘已实现）：** `MesOutbox` 将每次判定与每次已签名处置追加到仅追加的 `ebr.inspection.v1` 缓冲；`GET /api/mes/records?since=&limit=` 按偏移分页返回，并给出 `next_since` 支持断点续传。inspection 记录带阈值、PLC 回执与影子标志；review 记录通过 `sequence` 关联操作员、签名含义与电子签名。

---

## 9. GxP / 21 CFR Part 11 管控

| 要求 | 实现 |
|---|---|
| 审计追踪 | 仅追加、哈希链、防篡改（`central/audit.py`）；无修改/删除接口；校验端点报告首个异常事件 |
| 时间同步 | 所有边缘节点与中央服务通过 NTP/PTP 对时到经验证的时间源；IQ 检查 UTC 时钟漂移 |
| 电子签名 | 模型发布/回滚、范围/配置变更、验证执行/复核及记录处置必须签名；HMAC-SHA256 绑定规范化记录 + 签名人 + 含义 + 时间戳（`central/esign.py`、边缘 `Sha256.cpp`） |
| 访问控制 | 中央 API 基于角色：操作员、复核员、QA、管理员，权限分级；签名人必须与请求用户一致；最小权限 |
| 数据完整性 | ALCOA+——可归属、清晰、同步、原始、准确、完整、一致、持久、可用 |
| 记录关联 | 图像 ↔ `sequence_id` ↔ 模型版本 ↔ 阈值 ↔ PLC 应答 ↔ 人工操作 |
| 验证生命周期 | `central/validation.py` 实现 IQ（安装）、OQ（运行）、PQ（性能）方案（15 项检查、隔离工作区）；按站点执行并在投产前双签名 |
| 备份/恢复 | 经过测试的恢复流程；在存储层强制归档不可变；中央 SQLite 数据库 + 归档目录 + 签名密钥一并备份，并通过签名扫描与审计校验确认 |

系统对 PLC 是建议性的，PLC 保留自身已验证的安全逻辑。以这种方式划分验证边界，可使视觉系统的发布周期保持可控。

---

## 10. 只有几百张图像时的数据策略

1. **建模前先过审计门禁。** 标注一致性检查（两名标注员，Cohen's kappa）、重复/近重复检测、逐批次元数据、类别计数和图像质量筛查。未通过不得训练。已由 `training/data_audit.py` 实现（输出报告与关口退出码，并按批次顺序分配 train/val/test 划分）。
2. **按生产批次和时间划分，绝不随机划分。** 随机划分会泄漏同一运行中的近重复帧，产生虚假指标。锁定测试集来自独立生产日。
3. **数据增强：** 光度类（亮度、对比度、gamma、颜色抖动以模拟光照漂移）、几何类（翻转、旋转、缩放）、随机擦除，以及使用小型精选缺陷图块库做复制粘贴式污染物合成。`training/generate_defects.py` 可生成可复现的合成冒烟测试集（见 `docs/DATASET.zh-CN.md`），它不能替代生产批次数据。
4. **困难负样本：** 看起来像缺陷的合格产品——残留物、阴影、褶皱、反光。这些是真实误剔的主要来源。`training/mine_hard_negatives.py` 按阈值归一化风险对真实为洁净的单元排序。
5. **异常基线：** 仅使用无缺陷图块拟合；正常模型绝不纳入缺陷。
6. **主动学习：** 不确定性采样与复核队列。影子模式的处置结果是最有价值的新标签。`training/active_learning.py` 合并判定不确定性与 `review.jsonl` 中待复核条目，并排除已复核标签。
7. **重训节奏：** 定期、由漂移告警或已复核边缘案例积累触发；每次发布重复 §11 流程。

---

## 11. 验收与验证流程

- **首要指标：** 漏检率（误收），并报告单侧 95% 置信上界。
- **次要指标：** 误剔率，带有协商确定的经济上限（待定项——建议默认 ≤ 2%）。
- **内部诊断：** 图块级准确率与定位一致性，跟踪但不纳入对外约定。
- **测试集：** 独立批次、贴近生产的照明与产品，包含对抗性案例（光照漂移、镜头污染、残留物）。
- **签批：** QA + 控制工程 + 数据科学，电子签名。测试集开封前冻结阈值。`training/freeze_evaluate.py` 实现已签名的 `thresholds.freeze.v1` 记录、带精确单侧 95% Clopper-Pearson 上界的锁定集评估，以及误拒率上限检查。
- **影子门禁：** 任何生产权限之前的强制阶段。持续时间取决于积累约定数量受污染测试样本所需的时间。

---

## 12. 仓库结构（建议）

```
edge-ai/
├── CMakeLists.txt                  # C++17 构建；EDGE_BUILD_TESTS 选项
├── configs/edge_node.example.ini   # 模拟器配置
├── include/edge/                   # 公共头文件：类型、接口、模块、后端
├── src/edge/                       # 实现 + 模拟器后端
├── apps/edge_inspector/main.cpp    # 可运行的边缘节点入口
├── tests/                          # CTest 套件（预处理、聚合、流水线、配置、日志、HTTP、指标、复核、MES）
├── frontend/                       # Vue3 + Vite 看板，构建到 dist 并由 nginx 托管
├── db/                             # PostgreSQL 表结构
├── docs/                           # 架构、部署、API、中央控制面、数据治理、申请模板（含中英文）
├── training/                       # 数据审计关口、采集/训练/导出、难负样本、主动学习、冻结/评估
├── central/                        # 中央控制面服务（SQLite）：注册中心、受约束配置、审计、归档、监控、电子签名、IQ/OQ/PQ
└── deploy/                         # nginx 配置、docker-compose、edge_server 与 central 的 systemd 单元
```

当前实现中，相机、推理、PLC 与日志后端均为接口，并通过配置选择 `sim`/文件实现；真实的海康威视 MVS、Paddle Inference C++、libmodbus 与 PostgreSQL 后端插入到相同接口之后。模拟相机会生成确定性的污染物与表面瑕疵图像，因此无需硬件即可测试完整的 PASS/FAIL 路径。各组件的当前状态见 §16。`training/` 现包含数据集生成器、果汁包装采集模拟器、自包含的 PP-LCNetV2 实现、训练/导出脚本、目录推理打分器，以及数据治理工具（`data_audit.py`、`mine_hard_negatives.py`、`active_learning.py`、`freeze_evaluate.py`）；本地已有导出的冒烟模型（git 忽略，绝不提交）。`central/` 是仅用标准库的 Python 服务（SQLite），提供带 RBAC 的 HTTP API、HMAC-SHA256 电子签名、哈希链审计、内容寻址归档、产线群监控与 IQ/OQ/PQ 验证器；详见 `docs/CENTRAL.zh-CN.md`。

---

## 13. 架构决策与待定问题

**本文档中已作出的决策**

| 编号 | 决策 | 理由 |
|---|---|---|
| ADR-001 | 对外单品 PASS/FAIL，内部按图块推理 | 保持 PLC 约定简单，同时保留根因数据 |
| ADR-002 | 监督分类器 + 异常门禁 | 覆盖训练集中没有样本的污染物类别 |
| ADR-003 | 任何视觉故障均失效安全；PLC 掌握联锁 | 符合“绝不流出受污染产品”与合规边界 |
| ADR-004 | C++17 边缘、Paddle Inference C++ + TensorRT；Python 训练 | 性能与仓库定位兼顾 |
| ADR-005 | 电子签名、分阶段模型发布并支持回滚 | GxP 与多产线安全 |
| ADR-006 | 按批次/时间划分，锁定测试集 | 防止泄漏导致的虚假信心 |

**阻碍实施的待定决策**

| # | 问题 | 责任人 | 建议默认值 |
|---|---|---|---|
| 1 | 相机具体型号、镜头、工作距离、分辨率 | 视觉工程师 | 500 万像素单色全局快门、GigE，按视场确定 |
| 2 | 皮带速度、剔除站距离、`T_decision` | 控制工程 | 500 ms，按实际布局确认 |
| 3 | PLC 品牌/型号与寄存器基地址 | 控制工程 | 以 §6 寄存器块为起点 |
| 4 | 具体漏检率目标与误剔上限 | QA + 生产 | 95% 置信下 < 0.1%；误剔 ≤ 2% |
| 5 | 图像留存期与归档介质 | QA / IT | 按 SOP，建议 12 个月，不可变对象存储 |
| 6 | MES/eBR 集成范围与接口 | IT | 不在当前范围；保持记录结构可导出 |
| 7 | 标称照明波长与频闪几何 | 视觉工程师 | 漫射白光 LED 频闪，经实验室试验确认 |
| 8 | 是否有未标注生产图像可用于预训练 | 数据科学 | 假设有；在影子模式期间采集 |

---

## 14. 风险

| 风险 | 缓解措施 |
|---|---|
| 类别严重不平衡、缺陷稀少 | 复制粘贴合成、困难负样本挖掘、异常门禁、置信上界报告 |
| 跨班次/跨产线光照漂移 | 频闪控制、光度增强、异常分数分布漂移告警 |
| 表面瑕疵标注主观性 | 双标注一致性门禁、明确标注指南、裁决机制 |
| 产线间域偏移 | 每条产线激活前做影子验证；中央注册中心追踪血缘 |
| GxP 验证负担 | 建议性边界、哈希链审计、从第一天起准备 IQ/OQ/PQ 方案 |
| Modbus 暴露面 | 隔离 OT VLAN、不假设认证、防火墙规则 |
| 剔除时序漂移 | PLC 管理的移位寄存器、`sequence_id` 连续性检查、基于距离的调试测试 |
| 误剔侵蚀良率 | 将误剔上限作为签批标准，而非事后补救 |

---

## 15. 分阶段路线图

| 阶段 | 退出门禁 |
|---|---|
| 0 — 数据审计与测量系统搭建 | 标注一致性通过；采集工装与照明固定；数据审计报告获批 |
| 1 — 离线模型基线 | 锁定测试集定义完成；带置信上界的指标；阈值冻结；模型卡起草 |
| 2 — 带模拟器的边缘骨架 | 相机模拟器 + Modbus 模拟器；单元/集成/HIL 测试通过；单线运行影子模式 |
| 3 — 真实相机与 PLC 集成 | 满足时延预算；故障注入证明失效安全；本地 HMI 与日志验证 |
| 4 — GxP 与中央控制面 | 审计链、电子签名、留存、监控、分阶段发布、IQ/OQ/PQ 执行 |
| 5 — 多产线扩展与 MES 对接 | 通过注册中心激活第二条产线；主动学习循环运行；范围内的 MES 接口 |

**当前进度：** 阶段 2 已完成（模拟器驱动的边缘骨架、HTTP 服务、Vue3 看板、日志）。阶段 3 各后端代码已完成，但需在现场完成 SDK/PLC 验证。阶段 4 的中央控制面与 GxP 管控已实现并本地验证（`central/`，13 个 Python 测试及 9 个 CTest 套件）；在取得生产授权前仍需按站点执行 IQ/OQ/PQ 并由 QA 会签。合成数据集生成器和果汁包装采集模拟器覆盖了阶段 0 的冒烟测试部分，并已在本地训练导出 PP-LCNetV2 冒烟模型。真实数据审计关口与贴近生产的阶段 1 离线基线尚未开始；合成结果不是验收证据。

---

## 16. 实现状态（2026-12-18）

本节为实时进度台账。每当实现变更改变了架构时，必须同步更新本节，并保持 `ARCHITECTURE.md` 的 §16 一致。

| 组件 / 领域 | 设计参考 | 状态 | 证据 / 说明 |
|---|---|---|---|
| 领域类型、后端接口、配置、日志 | §5、§7 | 已实现并验证 | `include/edge/`；C++17，无外部 SDK |
| 分块预处理 + 混合聚合器 | §5.2、§5.3 | 已实现并验证 | 单元测试覆盖洁净 / 污染 / 冲突场景 |
| 有序判定流水线、失效安全、心跳 | §4、§6、§7 | 已实现并验证 | 任何故障均产生 `UNKNOWN`；绝无静默 `PASS` |
| 影子模式（`decision.shadow_mode`） | §4、§11 | 已实现并验证 | 照常判定并记录 `shadow=true`，绝不写 PLC；`/api/status` 报告 `shadow_mode`；视觉故障仍为 UNKNOWN |
| 模拟相机 / 推理 / PLC 后端 | §5、§6、§7 | 已实现并验证 | 确定性图像；9/9 CTest 通过 |
| 常驻 `edge_server` + HTTP API + Vue3 看板 | §3、§7 | 已实现并验证 | `/api/health`、`/api/status`、`/api/results`、`/api/defects`、`/api/review`、`/api/mes/records`、`/metrics`；通过 nginx 配置对外服务 |
| 逐缺陷详情 + 相机归属 | §4 步骤 8、§7 | 已实现并验证 | 结构化缺陷记录贯穿 API、文件日志、PostgreSQL 表结构 |
| 文件日志（哈希链 JSONL） | §7、§9 | 已实现并验证 | 仅追加；每条记录带校验和 |
| PostgreSQL 日志（`database.backend=postgres`） | §7、§9 | 已实现，编译验证 | libpq 适配器位于 `IJournal` 之后；表结构见 `db/schema.sql` |
| 海康威视 MVS 相机（`MV-CS050-10GM`） | §5.1 | 代码完成，未用 SDK 编译 | `MV_CC_*` 调用序列；目标机需 `MVS_ROOT` |
| Paddle Inference C++ 后端 | §5.3 | 代码完成，未用 SDK 编译 | `AnalysisConfig`/`CreatePredictor`；需 `PADDLE_ROOT` 与导出模型 |
| Modbus TCP PLC + 应答握手 | §6 | 代码完成，未用 SDK 编译 | 十寄存器块、应答轮询；需 `MODBUS_ROOT` 并确认 PLC 寄存器 |
| 合成缺陷数据集生成器 | §10 | 已实现并验证 | `training/generate_defects.py`；100 张缺陷 + 20 张洁净图，含 bbox 清单 |
| 果汁包装采集模拟器 | §5.1、§10 | 已实现并验证 | `training/make_base_image.py`、`training/capture_simulator.py`；尺寸/角度/位置/形变/畸变/色彩/模糊/JPEG 变化，120 张采集图 + bbox 清单 |
| PP-LCNetV2 模型 + 训练/导出 | §5.3、§10 | 已实现，本地验证 | `training/pplcnet_v2.py`、`training/train_inspection_model.py`；scale 0.5，导出 `[1,1,224,224]`→`[1,3]`；模型/checkpoint 被 git 忽略 |
| 目录推理打分器 + 指标 | §5.3、§11 | 已实现并验证 | `training/infer_capture_dir.py`；网格切图、manifest 过滤、误收/误拒统计 |
| 合成采集图上的冒烟模型 | §2、§5.3、§11 | 已验证，非验收 | 120 单元：33 正确拦截、3 误收、84 正确放行、0 误拒；微小瑕疵与洁净分数重叠 |
| 锁定测试评估 / 签名阈值冻结 | §2、§11 | 已实现并验证（夹具演练） | `training/freeze_evaluate.py`（`thresholds.freeze.v1`、`locked_evaluation.v1`）、精确 Clopper-Pearson 上界、签名报告；正式签批仍需真实锁定批次 |
| 数据审计关口、难负样本挖掘、主动学习 | §10 | 已实现并验证 | `training/data_audit.py`、`training/mine_hard_negatives.py`、`training/active_learning.py`；`training/test_governance.py`；合成采集集会被审计关口正确拒绝 |
| 中央注册中心、受约束配置、审计、归档、监控 | §8 | 已实现并验证 | `central/`：`registry.py`（分阶段发布/回滚）、`config_service.py`（签名范围）、`audit.py`（哈希链）、`archive.py`（留存/法务保留/干跑）、`monitoring.py`、`server.py`（RBAC HTTP API）；`central/test_central.py`（7 项测试） |
| GxP 电子签名、IQ/OQ/PQ、留存策略落地 | §9 | 已实现并验证 | `central/esign.py` HMAC-SHA256；`central/validation.py` 15 项 IQ/OQ/PQ 检查与双签名 `validation.report.v1`；`central/verification.py` 跨记录签名扫描；`central/test_validation.py`（6 项测试）；docs/CENTRAL.zh-CN.md |
| 边缘 Prometheus 指标（`GET /metrics`） | §8 | 已实现并验证 | 判定计数、延迟直方图、`units/min`、健康/模式/模型版本；`tests/test_metrics` |
| HMI 复核队列 / 电子签名处置 | §8、§9 | 已实现并验证 | `ReviewQueue` + `review.jsonl`；`GET/POST /api/review`；HMAC-SHA256 签名；Vue 复核面板；`tests/test_review` |
| MES 对接（eBR 记录导出） | §8 | 已实现并验证 | `MesOutbox` + `GET /api/mes/records`；含阈值与签名的 `ebr.inspection.v1` inspection/review 记录；`tests/test_mes` |

**图例：** "已实现并验证" = 本地构建和测试通过且无需外部 SDK；"代码完成，未用 SDK 编译" = 按公开 SDK API 编写，但需在目标机安装真实 SDK 后验证；"未开始" = 尚无实现。

**后续动作（按顺序）：** （1）确定 §13 中待定决策 1–5；（2）在目标机上编译三个 SDK 后端，将 `models/inspection` 指向导出的冒烟模型，并对 Modbus 应答路径做故障注入测试；（3）在单线以 `shadow_mode=true` 运行合成模型，同时进行人工判定并采集贴近生产的锁定测试集，随后冻结阈值；（4）在目标机上使用站点专属签名密钥执行站点 IQ/OQ/PQ（`python3 -m central.validation run --protocol ALL ...`）并取得独立 QA 复核签名；（5）在取得生产授权前接通边缘到中央的自动指标/归档转发与非本机备份。
